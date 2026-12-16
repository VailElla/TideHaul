package torrent

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/anacrolix/torrent"
	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/anacrolix/torrent/storage"
	"golang.org/x/time/rate"

	"pandl/internal/config"
	"pandl/internal/engine"
	"pandl/internal/queue"
	"pandl/internal/share"
)

// 本地做种：parent\<名字>\ 下的文件做成种子（files 只有一个键 "" 时是单文件种子 parent\<名字>），
// 用另一个 BT 客户端做种（不连 DHT、Tracker）。
func seed(t *testing.T, parent, name string, files map[string][]byte, uploadBps int) (*metainfo.MetaInfo, *torrent.Client) {
	t.Helper()
	root := filepath.Join(parent, name)
	for rel, data := range files {
		p := filepath.Join(root, filepath.FromSlash(rel))
		if rel == "" {
			p = root
		}
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, data, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	info := metainfo.Info{PieceLength: 64 << 10}
	if err := info.BuildFromFilePath(root); err != nil {
		t.Fatal(err)
	}
	ib, err := bencode.Marshal(info)
	if err != nil {
		t.Fatal(err)
	}
	mi := &metainfo.MetaInfo{InfoBytes: ib}
	return mi, seedInfo(t, parent, mi, uploadBps)
}

// seedInfo 用另一个 BT 客户端给 parent 里的 mi 做种。
func seedInfo(t *testing.T, parent string, mi *metainfo.MetaInfo, uploadBps int) *torrent.Client {
	t.Helper()
	info, err := mi.UnmarshalInfo()
	if err != nil {
		t.Fatal(err)
	}
	cfg := torrent.NewDefaultClientConfig()
	cfg.DataDir = parent
	cfg.Seed = true
	loopback(cfg)
	cfg.ListenPort = 0
	if uploadBps > 0 {
		cfg.UploadRateLimiter = rate.NewLimiter(rate.Limit(uploadBps), 64<<10)
	}
	cfg.DefaultStorage = storage.NewFileOpts(storage.NewFileClientOpts{ClientBaseDir: parent, DisableMmap: true})
	cl, err := torrent.NewClient(cfg)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cl.Close() })
	tt, err := cl.AddTorrent(mi)
	if err != nil {
		t.Fatal(err)
	}
	<-tt.GotInfo()
	if err := tt.VerifyData(); err != nil {
		t.Fatal(err)
	}
	if tt.BytesCompleted() != info.TotalLength() {
		t.Fatalf("做种的数据不完整：%d/%d", tt.BytesCompleted(), info.TotalLength())
	}
	return cl
}

// The fixture connects peers directly over TCP. Binding UDP to the same
// ephemeral port can fail on Windows when that UDP port is reserved.
func loopback(cfg *torrent.ClientConfig) {
	cfg.NoDHT = true
	cfg.DisableUTP = true
	cfg.DisableTrackers = true
	cfg.ListenHost = func(string) string { return "127.0.0.1" }
	cfg.DisableIPv6 = true
}

func testManager(t *testing.T, seeder *torrent.Client) *Manager {
	m := New(t.TempDir(), nil)
	m.testConfig = loopback
	m.noTrackers = true
	m.testAdded = func(tt *torrent.Torrent) { tt.AddClientPeer(seeder) }
	t.Cleanup(m.Close)
	return m
}

func random(n int) []byte {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return b
}

func open(t *testing.T, m *Manager, mi *metainfo.MetaInfo) *session {
	t.Helper()
	if err := m.remember(mi); err != nil {
		t.Fatal(err)
	}
	p := NewProvider(m)
	f := filepath.Join(t.TempDir(), "x.torrent")
	var buf bytes.Buffer
	if err := mi.Write(&buf); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(f, buf.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
	s, err := p.Open(context.Background(), share.Link{Provider: ProviderID, URL: f, Extra: map[string]string{"kind": "file"}}, "")
	if err != nil {
		t.Fatal(err)
	}
	return s.(*session)
}

// 多文件种子只勾选一部分：勾选的下全、内容对；没勾选的不留在下载文件夹里（连空文件夹一起）。
func TestFetchSelectedFiles(t *testing.T) {
	files := map[string][]byte{
		"a.bin":     random(700 << 10),
		"sub/b.bin": random(300 << 10),
		"c.txt":     random(5 << 10),
	}
	mi, seeder := seed(t, t.TempDir(), "测试种子", files, 0)
	m := testManager(t, seeder)
	s := open(t, m, mi)
	if s.Title() != "测试种子" {
		t.Fatalf("标题 %q", s.Title())
	}
	root, _ := s.List(context.Background(), "")
	var pick []share.Entry
	for _, e := range root {
		if !e.IsDir { // a.bin、c.txt；不选 sub\b.bin
			pick = append(pick, e)
		}
	}
	if len(pick) != 2 || len(root) != 3 || !root[0].IsDir {
		t.Fatalf("根目录 %+v", root)
	}
	name, size, raw, err := s.Bundle(pick)
	if err != nil || name != "测试种子" || size != int64(len(files["a.bin"])+len(files["c.txt"])) {
		t.Fatalf("Bundle：%q %d %v", name, size, err)
	}
	src, err := NewResolver(m).Resolve(context.Background(), raw, false)
	if err != nil {
		t.Fatal(err)
	}
	if len(src.Manifest) != 2 || src.Manifest[0].Path != "a.bin" || src.Manifest[1].Path != "c.txt" ||
		src.Manifest[0].Size+src.Manifest[1].Size != size {
		t.Fatalf("unexpected selected-file manifest: %+v", src.Manifest)
	}
	dest := filepath.Join(t.TempDir(), "测试种子.pandl")
	var last int64
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	if err := src.Fetch(ctx, dest, func(p engine.FetchProgress) { last = p.Done }); err != nil {
		t.Fatal(err)
	}
	if last != size {
		t.Fatalf("最后汇报 %d / %d", last, size)
	}
	for _, rel := range []string{"a.bin", "c.txt"} {
		got, err := os.ReadFile(filepath.Join(dest, rel))
		if err != nil || !bytes.Equal(got, files[rel]) {
			t.Fatalf("%s 内容不对：%v", rel, err)
		}
	}
	left, _ := os.ReadDir(dest)
	if len(left) != 2 {
		var names []string
		for _, e := range left {
			names = append(names, e.Name())
		}
		t.Fatalf("下载文件夹里应该只有勾选的两个文件，实际：%v", names)
	}
}

// 单文件种子：写成 path 本身；中途暂停（取消）后再下，接着下完、内容对。
func TestFetchSingleFilePauseResume(t *testing.T) {
	data := random(3 << 20)
	mi, seeder := seed(t, t.TempDir(), "movie.mkv", map[string][]byte{"": data}, 1<<20)
	m := testManager(t, seeder)
	s := open(t, m, mi)
	root, _ := s.List(context.Background(), "")
	if len(root) != 1 || root[0].Name != "movie.mkv" || root[0].Size != int64(len(data)) {
		t.Fatalf("单文件种子的列表 %+v", root)
	}
	_, _, raw, err := s.Bundle(root)
	if err != nil {
		t.Fatal(err)
	}
	src, err := NewResolver(m).Resolve(context.Background(), raw, false)
	if err != nil {
		t.Fatal(err)
	}
	dest := filepath.Join(t.TempDir(), "movie.mkv.pandl")
	ctx, cancel := context.WithCancel(context.Background())
	var paused int64
	err = src.Fetch(ctx, dest, func(p engine.FetchProgress) {
		if p.Done > int64(len(data))/2 && paused == 0 {
			paused = p.Done
			cancel() // 下了一半多时暂停
		}
	})
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("暂停后应该返回 context.Canceled，实际 %v", err)
	}
	if paused <= 0 || paused >= int64(len(data)) {
		t.Fatalf("暂停时的进度 %d", paused)
	}
	// BT 只认整块校验过的数据：暂停时只收到一部分的块要重下，有几块这样的是随机的。数一数硬盘上有几块是完整的
	info, err := mi.UnmarshalInfo()
	if err != nil {
		t.Fatal(err)
	}
	disk, err := os.ReadFile(dest + ".part")
	if err != nil {
		t.Fatal(err)
	}
	var have int64
	for i := range info.NumPieces() {
		p := info.Piece(i)
		if end := p.Offset() + p.Length(); end <= int64(len(disk)) && sha1.Sum(disk[p.Offset():end]) == [20]byte(p.V1Hash().Unwrap()) {
			have += p.Length()
		}
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), time.Minute)
	defer cancel2()
	var received int64
	if err := src.Fetch(ctx2, dest, func(p engine.FetchProgress) { received = p.Received }); err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(dest)
	if err != nil || !bytes.Equal(got, data) {
		t.Fatalf("续传后内容不对：%v", err)
	}
	if _, err := os.Stat(dest + ".part"); err == nil {
		t.Fatal("留下了 .part 文件")
	}
	// 继续时只从网上收剩下的：已经下好的块核对一下就用，不重下
	if have == 0 || received > int64(len(data))-have {
		t.Fatalf("继续时从网上收了 %d 字节；暂停时收到 %d，其中完整的块 %d，一共 %d", received, paused, have, len(data))
	}
	t.Logf("暂停时收到 %d 字节，其中完整的块 %d；继续时从网上收了 %d 字节", paused, have, received)
}

// 设置里的限速对种子也有效，下载中途改了马上生效
func TestSpeedLimit(t *testing.T) {
	data := random(5 << 20)
	mi, seeder := seed(t, t.TempDir(), "movie.mkv", map[string][]byte{"": data}, 0)
	m := testManager(t, seeder)
	s := open(t, m, mi)
	root, _ := s.List(context.Background(), "")
	_, _, raw, err := s.Bundle(root)
	if err != nil {
		t.Fatal(err)
	}
	r := NewResolver(m)
	r.SetSpeedLimit(1 << 20)
	src, err := r.Resolve(context.Background(), raw, false)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	start := time.Now()
	dest := filepath.Join(t.TempDir(), "movie.mkv.pandl")
	if err := src.Fetch(ctx, dest, func(engine.FetchProgress) {}); err != nil {
		t.Fatal(err)
	}
	// 5 MB，先有 1 MB 的额度，剩下的每秒 1 MB（最后一次读到的不用等）
	if el := time.Since(start); el < 3*time.Second {
		t.Fatalf("限速 1 MB/s，5 MB 只用了 %v", el)
	} else {
		t.Logf("限速 1 MB/s：5 MB 用了 %.1f 秒", el.Seconds())
	}
	if got, err := os.ReadFile(dest); err != nil || !bytes.Equal(got, data) {
		t.Fatalf("内容不对：%v", err)
	}
	r.SetSpeedLimit(0)
	start = time.Now()
	if err := src.Fetch(ctx, filepath.Join(t.TempDir(), "2.pandl"), func(engine.FetchProgress) {}); err != nil {
		t.Fatal(err)
	}
	t.Logf("不限速：%.1f 秒", time.Since(start).Seconds())
}

func TestTaskSourceJSON(t *testing.T) {
	var src taskSource
	if err := json.Unmarshal([]byte(`{"ih":"0123456789abcdef0123456789abcdef01234567","files":[0,2]}`), &src); err != nil ||
		len(src.Files) != 2 {
		t.Fatal(err)
	}
}

// Exercise the actual local peer, queue rename and completion event together.
type completionSink chan queue.TaskView

func (sink completionSink) TaskUpdated(v queue.TaskView) {
	if v.Status == queue.StatusCompleted || v.Status == queue.StatusFailed {
		sink <- v
	}
}
func (completionSink) TaskRemoved(string)      {}
func (completionSink) Progress(queue.Progress) {}

func TestDirectoryManifestOnCompletionOnly(t *testing.T) {
	files := map[string][]byte{"a.bin": random(130 << 10), "sub/b.bin": random(90 << 10), "c.txt": random(1 << 10)}
	mi, seeder := seed(t, t.TempDir(), "group", files, 0)
	m := testManager(t, seeder)
	s := open(t, m, mi)
	root, _ := s.List(context.Background(), "")
	sub, _ := s.List(context.Background(), root[0].ID)
	name, size, raw, err := s.Bundle([]share.Entry{root[1], sub[0]})
	if err != nil {
		t.Fatal(err)
	}
	sink := make(completionSink, 1)
	dest := t.TempDir()
	if err := os.Mkdir(filepath.Join(dest, name), 0755); err != nil {
		t.Fatal(err)
	}
	q, err := queue.New(queue.Options{DataDir: t.TempDir(), Defaults: config.Defaults(dest), Events: sink})
	if err != nil {
		t.Fatal(err)
	}
	defer q.Close()
	q.Register(ProviderID, NewResolver(m))
	q.Start()
	added, err := q.Add(queue.AddRequest{Provider: ProviderID, Source: raw, Name: name, Size: size, Files: 2})
	if err != nil {
		t.Fatal(err)
	}
	select {
	case v := <-sink:
		if v.ID != added.ID || v.Status != queue.StatusCompleted || len(v.Manifest) != 2 || v.Name == name || v.Verified == "" {
			t.Fatalf("unexpected completion: %+v", v)
		}
		for _, output := range v.Manifest {
			data, err := os.ReadFile(filepath.Join(v.FilePath, output.Path))
			if err != nil || int64(len(data)) != output.Size || !bytes.Equal(data, files[filepath.ToSlash(output.Path)]) {
				t.Fatalf("manifest does not match bytes on disk: %+v (%v)", output, err)
			}
		}
		if len(q.List()[0].Manifest) != 0 {
			t.Fatal("snapshot must not carry a registration event")
		}
	case <-time.After(30 * time.Second):
		t.Fatal("timeout waiting for BT completion")
	}
}
