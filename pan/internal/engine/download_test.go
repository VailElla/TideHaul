package engine

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// testServer 模拟各种“不听话”的下载服务器。
type testServer struct {
	data        []byte
	ignoreRange bool          // 忽略 Range，总是返回整个文件
	noLength    bool          // 不返回 Content-Length（分块传输）
	dropEvery   int32         // 每第 N 个请求传到一半时强行断开
	slow        time.Duration // 每发送 32KB 睡多久
	slowStart0  time.Duration // 只对从 0 开始的请求限速（模拟一条慢连接）
	slowAt      int64         // 从这个位置开始的请求特别慢（0 表示不用）
	slowAtDelay time.Duration
	checkToken  bool  // URL 里的 t 参数必须等于当前 token，否则 403
	rotateEvery int32 // 每 N 个请求换一次 token（模拟下载地址过期）
	status      int   // 不为 0 时所有请求都返回这个状态码
	// 先快后慢（模拟夸克非会员）：每个请求前 burst 字节不限速，之后每 32KB 睡 burstSlow；
	// burstOncePerURL：同一个下载地址（t 参数）只有第一个请求有高速（模拟按地址限速，要换地址才行）
	burst           int
	burstSlow       time.Duration
	burstOncePerURL bool
	burstSeen       sync.Map
	hangAfter       int           // 每个请求传这么多字节以后就不动了，也不断开（模拟跨国线路、手机网络）
	hangFirst       int32         // 前几个请求一点数据都不给，也不断开
	firstDelay      time.Duration // 每个请求等这么久才开始给数据

	token  atomic.Int32
	reqs   atomic.Int32
	served atomic.Int64

	mu     sync.Mutex
	starts []int64 // 每个请求的起始位置
}

func (s *testServer) takeStarts() []int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := s.starts
	s.starts = nil
	return out
}

func (s *testServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	n := s.reqs.Add(1)
	if rh := r.Header.Get("Range"); rh != "" {
		a, _, _ := strings.Cut(strings.TrimPrefix(rh, "bytes="), "-")
		v, _ := strconv.ParseInt(a, 10, 64)
		s.mu.Lock()
		s.starts = append(s.starts, v)
		s.mu.Unlock()
	}
	if s.status != 0 {
		w.WriteHeader(s.status)
		return
	}
	if s.checkToken {
		if r.URL.Query().Get("t") != strconv.Itoa(int(s.token.Load())) {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		if s.rotateEvery > 0 && n%s.rotateEvery == 0 {
			s.token.Add(1)
		}
	}
	size := int64(len(s.data))
	start, end := int64(0), size-1
	status := http.StatusOK
	if rh := r.Header.Get("Range"); rh != "" && !s.ignoreRange {
		spec := strings.TrimPrefix(rh, "bytes=")
		a, b, _ := strings.Cut(spec, "-")
		start, _ = strconv.ParseInt(a, 10, 64)
		if b != "" {
			end, _ = strconv.ParseInt(b, 10, 64)
		}
		if start >= size {
			w.Header().Set("Content-Range", fmt.Sprintf("bytes */%d", size))
			w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
			return
		}
		if end >= size {
			end = size - 1
		}
		status = http.StatusPartialContent
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, end, size))
	}
	if n <= s.hangFirst {
		<-r.Context().Done()
		return
	}
	if s.firstDelay > 0 {
		select {
		case <-r.Context().Done():
			return
		case <-time.After(s.firstDelay):
		}
	}
	body := s.data[start : end+1]
	if !s.noLength {
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
	}
	w.Header().Set("Content-Disposition", `attachment; filename="test file.bin"`)
	w.WriteHeader(status)
	drop := s.dropEvery > 0 && n%s.dropEvery == 0
	burst := s.burst
	if s.burstOncePerURL {
		if _, seen := s.burstSeen.LoadOrStore(r.URL.Query().Get("t"), true); seen {
			burst = 0
		}
	}
	const chunk = 32 * 1024
	for off := 0; off < len(body); off += chunk {
		e := off + chunk
		if e > len(body) {
			e = len(body)
		}
		if s.hangAfter > 0 && off >= s.hangAfter {
			w.(http.Flusher).Flush()
			<-r.Context().Done()
			return
		}
		if drop && off > len(body)/3 {
			panic(http.ErrAbortHandler) // 模拟连接被掐断
		}
		if _, err := w.Write(body[off:e]); err != nil {
			return
		}
		s.served.Add(int64(e - off))
		sleep := s.slow
		if s.burstSlow > 0 && e > burst {
			sleep = s.burstSlow
		}
		if start == 0 && s.slowStart0 > 0 {
			sleep = s.slowStart0
		}
		if s.slowAt > 0 && start == s.slowAt {
			sleep = s.slowAtDelay
		}
		if sleep > 0 {
			if f, ok := w.(http.Flusher); ok {
				f.Flush()
			}
			select {
			case <-r.Context().Done():
				return
			case <-time.After(sleep):
			}
		}
	}
}

func randomData(t *testing.T, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	return b
}

func testClient(t *testing.T) *http.Client {
	t.Helper()
	c, err := NewHTTPClient("")
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func staticSource(url string, size int64) SourceFunc {
	return func(ctx context.Context, refresh bool) (*Source, error) {
		return &Source{URL: url, Size: size}, nil
	}
}

func checkFile(t *testing.T, path string, want []byte) {
	t.Helper()
	got, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != len(want) {
		t.Fatalf("文件大小不对：got %d want %d", len(got), len(want))
	}
	if sha256.Sum256(got) != sha256.Sum256(want) {
		t.Fatalf("文件内容不一致")
	}
}

func run(t *testing.T, opts Options, src SourceFunc, st State) (*Download, error) {
	t.Helper()
	if opts.Client == nil {
		opts.Client = testClient(t)
	}
	if opts.Path == "" {
		opts.Path = filepath.Join(t.TempDir(), "out.bin.pandl")
	}
	d := New(opts, src, st)
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	err := d.Run(ctx)
	// 不变量：成功后已下载量必须正好等于文件大小（多了说明有数据被重复下载）
	if err == nil && d.Size() >= 0 && d.Downloaded() != d.Size() {
		t.Errorf("已下载量 %d 不等于文件大小 %d", d.Downloaded(), d.Size())
	}
	return d, err
}

func TestManyConnectionsNoOverlap(t *testing.T) {
	// 段很小、缓冲区很大、连接很多：最容易触发“拆分和写盘重叠”的情况
	ts := &testServer{data: randomData(t, 8<<20)}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 16, MinSplit: 64 << 10, BufSize: 1 << 20}, staticSource(srv.URL, -1), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
}

func TestMultiConnection(t *testing.T) {
	ts := &testServer{data: randomData(t, 8<<20)}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	d, err := run(t, Options{Path: path, Conns: 8, MinSplit: 256 << 10}, staticSource(srv.URL, -1), State{})
	if err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	if ts.reqs.Load() < 9 { // 1 次探测 + 至少 8 段
		t.Fatalf("应该使用多连接，实际请求数 %d", ts.reqs.Load())
	}
	if d.Downloaded() != int64(len(ts.data)) {
		t.Fatalf("Downloaded=%d", d.Downloaded())
	}
}

func TestDynamicSplit(t *testing.T) {
	// 从 0 开始的那条连接很慢，其他连接下完后应当把它劈开分担
	ts := &testServer{data: randomData(t, 4<<20), slowStart0: 20 * time.Millisecond}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	start := time.Now()
	_, err := run(t, Options{Path: path, Conns: 4, MinSplit: 64 << 10, BufSize: 64 << 10}, staticSource(srv.URL, int64(len(ts.data))), State{})
	if err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	// 慢连接单独下 1MB 需要 32 块 × 20ms ≈ 0.64 秒；有动态拆分应明显更快
	if el := time.Since(start); el > 600*time.Millisecond {
		t.Fatalf("动态拆分没有生效，用时 %v", el)
	}
	if ts.reqs.Load() <= 4 {
		t.Fatalf("应该发生了拆分，请求数 %d", ts.reqs.Load())
	}
}

func TestStragglerTakeover(t *testing.T) {
	// 4 条连接各分 2MB；最后一段的连接只有约 100KB/s，单靠它要将近 20 秒。
	// 剩余不到 2MB 无法对半拆分，必须靠“收尾接管”把它剩下的部分交给新连接。
	ts := &testServer{data: randomData(t, 8<<20), slowAt: 6 << 20, slowAtDelay: 300 * time.Millisecond}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 1 << 20, BufSize: 64 << 10}, staticSource(srv.URL, int64(len(ts.data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	if el := time.Since(start); el > 8*time.Second {
		t.Fatalf("慢连接没有被接管，用时 %v", el)
	}
}

func TestMaxChunkPerRequest(t *testing.T) {
	// 模拟百度：单次请求超过 512KB 就返回 403
	const maxChunk = 512 << 10
	data := randomData(t, 3<<20+12345)
	var reqs, tooBig atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		reqs.Add(1)
		a, b, _ := strings.Cut(strings.TrimPrefix(r.Header.Get("Range"), "bytes="), "-")
		start, _ := strconv.ParseInt(a, 10, 64)
		end, _ := strconv.ParseInt(b, 10, 64)
		if b == "" || end-start+1 > maxChunk {
			tooBig.Add(1)
			w.WriteHeader(http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, end, len(data)))
		w.Header().Set("Content-Length", strconv.FormatInt(end-start+1, 10))
		w.WriteHeader(http.StatusPartialContent)
		w.Write(data[start : end+1])
	}))
	defer srv.Close()
	src := func(context.Context, bool) (*Source, error) {
		return &Source{URL: srv.URL, Size: int64(len(data)), MaxChunk: maxChunk}, nil
	}
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 256 << 10, BufSize: 100 << 10}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	if tooBig.Load() != 0 {
		t.Fatalf("不应发出超过上限的请求，实际 %d 次", tooBig.Load())
	}
	if want := int32(len(data) / maxChunk); reqs.Load() < want {
		t.Fatalf("应按块分多次请求：%d < %d", reqs.Load(), want)
	}
}

func TestRetryOnDroppedConnections(t *testing.T) {
	ts := &testServer{data: randomData(t, 6<<20), dropEvery: 3}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 6, MinSplit: 256 << 10}, staticSource(srv.URL, -1), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
}

func TestPauseAndResume(t *testing.T) {
	// 每条连接约 1.6MB/s，4 条连接下完 8MB 约需 1.3 秒，400ms 时一定还没下完
	ts := &testServer{data: randomData(t, 8<<20), slow: 20 * time.Millisecond}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	opts := Options{Path: path, Conns: 4, MinSplit: 128 << 10, BufSize: 64 << 10, Client: testClient(t)}

	d := New(opts, staticSource(srv.URL, -1), State{})
	ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
	err := d.Run(ctx)
	cancel()
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("应该因为暂停而中断，实际：%v", err)
	}
	st := d.State()
	done1 := d.Downloaded()
	if !st.Started || done1 <= 0 || done1 >= int64(len(ts.data)) || len(st.Segments) == 0 {
		t.Fatalf("暂停时的进度不对：done=%d segs=%d", done1, len(st.Segments))
	}

	ts.takeStarts()
	d2 := New(opts, staticSource(srv.URL, -1), st)
	if d2.Downloaded() != done1 {
		t.Fatalf("恢复后已下载量不对：%d != %d", d2.Downloaded(), done1)
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel2()
	if err := d2.Run(ctx2); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	// 续传时的每个请求都必须从“暂停时尚未完成”的区域开始，不能重新下载已完成的部分
	// （第一个请求是探测，从 0 开始，跳过）
	starts := ts.takeStarts()
	if len(starts) < 2 {
		t.Fatalf("续传请求太少：%v", starts)
	}
	for _, p := range starts[1:] {
		ok := false
		for _, s := range st.Segments {
			if p >= s.Start+s.Done && p < s.End {
				ok = true
				break
			}
		}
		if !ok {
			t.Fatalf("续传时从已完成的位置 %d 重新下载了（暂停时未完成的段：%+v）", p, st.Segments)
		}
	}
}

func TestRefreshExpiredLink(t *testing.T) {
	// 每服务 2 个请求就换一次 token：最初的 4 条连接里必然有请求拿到过期地址
	ts := &testServer{data: randomData(t, 4<<20), checkToken: true, rotateEvery: 2}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	var refreshes atomic.Int32
	src := func(ctx context.Context, refresh bool) (*Source, error) {
		if refresh {
			refreshes.Add(1)
		}
		return &Source{URL: fmt.Sprintf("%s/?t=%d", srv.URL, ts.token.Load()), Size: int64(len(ts.data))}, nil
	}
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 128 << 10}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	if refreshes.Load() == 0 {
		t.Fatal("应该触发过地址刷新")
	}
}

func TestServerWithoutRange(t *testing.T) {
	ts := &testServer{data: randomData(t, 3<<20), ignoreRange: true}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	// 平台说了大小、没说不支持分段 → 引擎先多连接尝试，发现不支持后自动降级
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 128 << 10}, staticSource(srv.URL, int64(len(ts.data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	// 大小未知 → 探测出不支持分段 → 直接单连接
	path2 := filepath.Join(t.TempDir(), "b.pandl")
	if _, err := run(t, Options{Path: path2, Conns: 4}, staticSource(srv.URL, -1), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path2, ts.data)
}

func TestUnknownSizeStream(t *testing.T) {
	ts := &testServer{data: randomData(t, 2<<20+123), ignoreRange: true, noLength: true}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	d, err := run(t, Options{Path: path, Conns: 4}, staticSource(srv.URL, -1), State{})
	if err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, ts.data)
	if d.Size() != int64(len(ts.data)) {
		t.Fatalf("Size=%d", d.Size())
	}
}

func TestDecryptWhileDownloading(t *testing.T) {
	plain := randomData(t, 5<<20+7)
	key, iv := randomData(t, 16), randomData(t, 16)
	block, _ := aes.NewCipher(key)
	enc := make([]byte, len(plain))
	NewCTRAt(block, iv, 0).XORKeyStream(enc, plain)

	ts := &testServer{data: enc}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	src := func(ctx context.Context, refresh bool) (*Source, error) {
		return &Source{URL: srv.URL, Size: int64(len(enc)), Decrypt: func(off int64) cipher.Stream { return NewCTRAt(block, iv, off) }}, nil
	}
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 6, MinSplit: 100 << 10}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, plain)
}

func TestRateLimit(t *testing.T) {
	ts := &testServer{data: randomData(t, 4<<20)}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	start := time.Now()
	limiter := NewRateLimiter(2 << 20)
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 256 << 10, Limiter: limiter}, staticSource(srv.URL, -1), State{}); err != nil {
		t.Fatal(err)
	}
	// 每个动态拆分段的最后一块只记账，不等待；段数并不等于连接数。
	// 等共享限速器结清全部欠账再断言 4 MiB / 2 MiB/s，保留 4 秒上限。
	if err := limiter.WaitN(t.Context(), 0); err != nil {
		t.Fatal(err)
	}
	el := time.Since(start)
	checkFile(t, path, ts.data)
	if el < 1950*time.Millisecond || el > 4*time.Second {
		t.Fatalf("限速不准确：用时 %v", el)
	}
}

func TestEmptyFile(t *testing.T) {
	ts := &testServer{data: []byte{}}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.pandl")
	if _, err := run(t, Options{Path: path, Conns: 4}, staticSource(srv.URL, -1), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, nil)
}

func TestNotFoundFails(t *testing.T) {
	ts := &testServer{status: http.StatusNotFound}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	_, err := run(t, Options{Conns: 2}, staticSource(srv.URL, 1<<20), State{})
	if err == nil {
		t.Fatal("应该失败")
	}
	if ts.reqs.Load() > 20 {
		t.Fatalf("不应该无限重试，请求了 %d 次", ts.reqs.Load())
	}
}

func TestProbeFileName(t *testing.T) {
	ts := &testServer{data: []byte("hello")}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	info, err := Probe(context.Background(), testClient(t), srv.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	if info.Size != 5 || !info.Ranges || info.FileName != "test file.bin" {
		t.Fatalf("探测结果不对：%+v", info)
	}
}

func TestCTRAtMatchesSequential(t *testing.T) {
	key, iv := randomData(t, 16), make([]byte, 16)
	for i := range 8 {
		iv[8+i] = 0xff // 让低 64 位接近溢出，验证进位
	}
	block, _ := aes.NewCipher(key)
	plain := randomData(t, 1000)
	full := make([]byte, len(plain))
	NewCTRAt(block, iv, 0).XORKeyStream(full, plain)
	for _, off := range []int{1, 15, 16, 17, 333, 999} {
		part := make([]byte, len(plain)-off)
		NewCTRAt(block, iv, int64(off)).XORKeyStream(part, plain[off:])
		if !bytes.Equal(part, full[off:]) {
			t.Fatalf("偏移 %d 处解密结果不一致", off)
		}
	}
}

// 把「先快后慢」检测的时间缩短，测完恢复
func fastSlowWatch(t *testing.T) {
	t.Helper()
	w, mp, mr, ra, sp, gap, ra2, rg := slowWindow, slowMinPeak, slowMaxRate, slowRatio, slowSpan, slowCutGap, slowRenewAfter, slowRenewGap
	slowWindow, slowMinPeak, slowMaxRate, slowRatio, slowSpan = 40*time.Millisecond, 4<<20, 4<<20, 0.5, 2
	slowCutGap, slowRenewAfter, slowRenewGap = 10*time.Millisecond, 150*time.Millisecond, 0
	t.Cleanup(func() {
		slowWindow, slowMinPeak, slowMaxRate, slowRatio, slowSpan = w, mp, mr, ra, sp
		slowCutGap, slowRenewAfter, slowRenewGap = gap, ra2, rg
	})
}

func TestReconnectWhenThrottled(t *testing.T) {
	fastSlowWatch(t)
	data := randomData(t, 4<<20)
	for _, on := range []bool{false, true} {
		ts := &testServer{data: data, burst: 512 << 10, burstSlow: 20 * time.Millisecond}
		srv := httptest.NewServer(ts)
		path := filepath.Join(t.TempDir(), "q.pandl")
		src := func(ctx context.Context, refresh bool) (*Source, error) {
			return &Source{URL: srv.URL, Size: int64(len(data)), ReconnectSlow: on}, nil
		}
		start := time.Now()
		if _, err := run(t, Options{Path: path, Conns: 1, MinSplit: 64 << 10}, src, State{}); err != nil {
			t.Fatal(err)
		}
		checkFile(t, path, data)
		t.Logf("ReconnectSlow=%v：%v，请求 %d 次", on, time.Since(start).Round(time.Millisecond), ts.reqs.Load())
		if on && ts.reqs.Load() < 3 {
			t.Errorf("先快后慢时应该断开重连好几次，实际只请求了 %d 次", ts.reqs.Load())
		}
		if !on && ts.reqs.Load() != 1 {
			t.Errorf("没开 ReconnectSlow 时不该重连，实际请求了 %d 次", ts.reqs.Load())
		}
		srv.Close()
	}
}

func TestRenewURLWhenReconnectDoesNotHelp(t *testing.T) {
	fastSlowWatch(t)
	data := randomData(t, 3<<20)
	ts := &testServer{data: data, burst: 512 << 10, burstSlow: 20 * time.Millisecond, burstOncePerURL: true}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	var gen atomic.Int32
	src := func(ctx context.Context, refresh bool) (*Source, error) {
		if refresh {
			gen.Add(1)
		}
		return &Source{URL: fmt.Sprintf("%s/?t=%d", srv.URL, gen.Load()), Size: int64(len(data)), ReconnectSlow: true}, nil
	}
	path := filepath.Join(t.TempDir(), "r.pandl")
	if _, err := run(t, Options{Path: path, Conns: 1, MinSplit: 64 << 10}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	if gen.Load() < 1 {
		t.Errorf("同一地址重连没用时应该换新地址，实际没换（请求 %d 次）", ts.reqs.Load())
	}
	t.Logf("换了 %d 次地址，请求 %d 次", gen.Load(), ts.reqs.Load())
}

func TestNoReconnectWhenAlwaysSlow(t *testing.T) {
	// 一直都慢（没有「先快」）：不该反复重连
	fastSlowWatch(t)
	data := randomData(t, 1<<20)
	ts := &testServer{data: data, slow: 20 * time.Millisecond}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	src := func(ctx context.Context, refresh bool) (*Source, error) {
		return &Source{URL: srv.URL, Size: int64(len(data)), ReconnectSlow: true}, nil
	}
	path := filepath.Join(t.TempDir(), "s.pandl")
	if _, err := run(t, Options{Path: path, Conns: 1, MinSplit: 64 << 10}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	if ts.reqs.Load() != 1 {
		t.Errorf("一直慢时不该重连，实际请求了 %d 次", ts.reqs.Load())
	}
}

// 每条连接放一点数据就不动了：很快发现、重连接着下，不能每次都干等 StallTimeout
func TestReconnectsSoonAfterStall(t *testing.T) {
	first, least := stallFirst, stallMin
	stallFirst, stallMin = 400*time.Millisecond, 100*time.Millisecond
	t.Cleanup(func() { stallFirst, stallMin = first, least })
	data := randomData(t, 4<<20)
	ts := &testServer{data: data, hangAfter: 512 << 10}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "h.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 1, MinSplit: 64 << 10, StallTimeout: 8 * time.Second}, staticSource(srv.URL, int64(len(data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	if el := time.Since(start); el > 8*time.Second || ts.reqs.Load() < 8 {
		t.Fatalf("用了 %v，请求 %d 次", el, ts.reqs.Load())
	}
}

func TestStallWaitAdapts(t *testing.T) {
	d := New(Options{Path: "x", Client: testClient(t)}, nil, State{})
	web := &Source{}
	want := func(s time.Duration) {
		t.Helper()
		if got := d.stallAfter(web); got != s*time.Second && got != s*time.Second/2 {
			t.Fatalf("等 %v，应该是 %v", got, s*time.Second)
		}
	}
	want(15)
	d.stalled(web, true)
	want(15) // 7.5 秒
	for range 3 {
		d.stalled(web, true)
	}
	if got := d.stallAfter(web); got != stallMin {
		t.Fatalf("重连一直有用时应该降到最短：%v", got)
	}
	for range 5 {
		d.stalled(web, false)
	}
	want(30) // 重连也没数据：放宽回去，不要反复重连
	tg := &Source{Open: func(context.Context, int64, int64) (io.ReadCloser, error) { return nil, nil }}
	d.stalled(web, true)
	d.stalled(tg, true)
	if d.stallAfter(tg) != 300*time.Second || d.stallAfter(web) != 15*time.Second {
		t.Fatalf("一整块一整块交数据的来源不能缩短：%v %v", d.stallAfter(tg), d.stallAfter(web))
	}
}

// 把收尾接管的等待时间缩短，测完恢复
func fastSteal(t *testing.T, age, idle time.Duration) {
	t.Helper()
	a, i, w := stealMinAge, stealIdle, idleWait
	stealMinAge, stealIdle, idleWait = age, idle, 10*time.Millisecond
	t.Cleanup(func() { stealMinAge, stealIdle, idleWait = a, i, w })
}

// 每条连接只放 32KB 就不动了。别的连接来接管时，已经收到的要留着：以前都扔掉重来，
// 几条连接轮流接管、轮流扔，最后一点永远下不完（用户说的「卡在 99%」）
func TestTailOnFlakyLine(t *testing.T) {
	fastSteal(t, 60*time.Millisecond, 40*time.Millisecond)
	data := randomData(t, 1<<20)
	ts := &testServer{data: data, hangAfter: 32 << 10}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "t.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 1 << 20, StallTimeout: 20 * time.Second}, staticSource(srv.URL, int64(len(data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	t.Logf("用了 %v，请求 %d 次", time.Since(start).Round(time.Millisecond), ts.reqs.Load())
	if el := time.Since(start); el > 15*time.Second {
		t.Fatalf("用了 %v", el)
	}
}

// 有一条连接从头到尾没给数据：别的连接接走它那份、下完以后，不能再干等它超时
func TestFinishDoesNotWaitForStuckConnection(t *testing.T) {
	fastSteal(t, 100*time.Millisecond, 80*time.Millisecond)
	data := randomData(t, 3<<20)
	ts := &testServer{data: data, hangFirst: 1}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "w.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 3, MinSplit: 1 << 20, StallTimeout: 20 * time.Second}, staticSource(srv.URL, int64(len(data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	if el := time.Since(start); el > 5*time.Second {
		t.Fatalf("干等了卡死的连接：%v", el)
	}
}

// 每条连接都要等一会儿才有数据（节点远）：等得比「太慢」的标准还久时，不能一直换来换去、谁也等不到数据
func TestSlowStartIsNotStolenForever(t *testing.T) {
	fastSteal(t, 50*time.Millisecond, 30*time.Millisecond)
	data := randomData(t, 300<<10)
	ts := &testServer{data: data, firstDelay: 300 * time.Millisecond}
	srv := httptest.NewServer(ts)
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "s.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 64 << 10, StallTimeout: 20 * time.Second}, staticSource(srv.URL, int64(len(data))), State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	t.Logf("用了 %v，请求 %d 次", time.Since(start).Round(time.Millisecond), ts.reqs.Load())
	if el := time.Since(start); el > 5*time.Second || ts.reqs.Load() > 40 {
		t.Fatalf("用了 %v，请求 %d 次", el, ts.reqs.Load())
	}
}

// 收得很慢时也要隔一会儿就写盘：进度看得见，软件被关掉也少丢
func TestSlowConnectionFlushes(t *testing.T) {
	old := flushEvery
	flushEvery = 50 * time.Millisecond
	t.Cleanup(func() { flushEvery = old })
	data := randomData(t, 320<<10)
	ts := &testServer{data: data, slow: 40 * time.Millisecond} // 每 40ms 给 32KB
	srv := httptest.NewServer(ts)
	defer srv.Close()
	d := New(Options{Path: filepath.Join(t.TempDir(), "f.pandl"), Conns: 1, Client: testClient(t)}, staticSource(srv.URL, int64(len(data))), State{})
	done := make(chan error, 1)
	go func() { done <- d.Run(context.Background()) }()
	seen := map[int64]bool{}
	for {
		select {
		case err := <-done:
			if err != nil {
				t.Fatal(err)
			}
			if len(seen) < 4 {
				t.Fatalf("进度只动了 %d 下：要等缓冲区满（1MB）才写盘", len(seen))
			}
			return
		case <-time.After(5 * time.Millisecond):
			seen[d.Downloaded()] = true
		}
	}
}

// slowBlocks 一整块一整块地给数据（像 Telegram）：每块要等 wait 才到，读到一半被取消就什么都拿不到
type slowBlocks struct {
	ctx      context.Context
	data     []byte
	pos, end int64
	block    int64
	wait     time.Duration
	ready    []byte
}

func (b *slowBlocks) Read(p []byte) (int, error) {
	if len(b.ready) == 0 {
		if b.pos >= b.end {
			return 0, io.EOF
		}
		select {
		case <-b.ctx.Done():
			return 0, b.ctx.Err()
		case <-time.After(b.wait):
		}
		e := min(b.pos+b.block, b.end)
		b.ready, b.pos = b.data[b.pos:e], e
	}
	n := copy(p, b.ready)
	b.ready = b.ready[n:]
	return n, nil
}

func (b *slowBlocks) Close() error { return nil }

// 一块的时间比「停了多久算卡住」还长时，收尾也要能下完，不能一直换连接、每次都从头等这一块
func TestBlockSourceTail(t *testing.T) {
	fastSteal(t, 60*time.Millisecond, 40*time.Millisecond)
	data := randomData(t, 1<<20)
	var opened atomic.Int32
	src := func(context.Context, bool) (*Source, error) {
		return &Source{Size: int64(len(data)), Open: func(ctx context.Context, off, end int64) (io.ReadCloser, error) {
			opened.Add(1)
			return &slowBlocks{ctx: ctx, data: data, pos: off, end: end, block: 128 << 10, wait: 150 * time.Millisecond}, nil
		}}, nil
	}
	path := filepath.Join(t.TempDir(), "b.pandl")
	start := time.Now()
	if _, err := run(t, Options{Path: path, Conns: 4, MinSplit: 1 << 20}, src, State{}); err != nil {
		t.Fatal(err)
	}
	checkFile(t, path, data)
	t.Logf("用了 %v，开了 %d 次", time.Since(start).Round(time.Millisecond), opened.Load())
	if el := time.Since(start); el > 5*time.Second || opened.Load() > 12 { // 一条连接老老实实下要 1.2 秒
		t.Fatalf("用了 %v，开了 %d 次", el, opened.Load())
	}
}

// 磁盘不支持稀疏文件（U 盘、移动硬盘的 exFAT）：切成小段从前往后领，不往远处写
func TestInitialSegmentsWithoutSparse(t *testing.T) {
	for _, c := range []struct {
		size  int64
		front bool
		want  int
	}{{100 << 20, false, 8}, {100 << 20, true, 8}, {1 << 30, false, 8}, {1 << 30, true, 64}, {40 << 30, false, 8}, {40 << 30, true, 512}, {3 << 20, true, 3}} {
		segs := initialSegments(c.size, true, 8, 1<<20, c.front)
		at := int64(0)
		for _, s := range segs {
			if s.start != at || s.end <= s.start {
				t.Fatalf("%+v：段没有接上：%d-%d，应该从 %d 开始", c, s.start, s.end, at)
			}
			at = s.end
		}
		if len(segs) != c.want || at != c.size {
			t.Fatalf("%+v：%d 段，到 %d", c, len(segs), at)
		}
	}
}
