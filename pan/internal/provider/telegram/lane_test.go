package telegram

import (
	"context"
	"errors"
	"io"
	"log"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/pool"
	"github.com/gotd/td/tg"

	"pandl/internal/engine"
)

// simNet 模拟一条总速度有限的线路：几条连接分着用。一条连接一次只发一个回答，请求取消了也会把它发完（和 Telegram 一样）。
type simNet struct {
	rate    float64       // 总速度，字节/秒
	connect time.Duration // 新建一条连接要多久
	mu      sync.Mutex
	active  int
	sent    atomic.Int64
	conns   atomic.Int32
}

func (n *simNet) send(size int) {
	n.mu.Lock()
	n.active++
	n.mu.Unlock()
	last, left := time.Now(), float64(size)
	for left > 0 {
		time.Sleep(2 * time.Millisecond)
		now := time.Now()
		n.mu.Lock()
		left -= n.rate * now.Sub(last).Seconds() / float64(n.active)
		n.mu.Unlock()
		last = now
	}
	n.mu.Lock()
	n.active--
	n.mu.Unlock()
	n.sent.Add(int64(size))
}

type simConn struct {
	net   *simNet
	size  int64 // 文件大小
	ready chan struct{}
	turn  sync.Mutex
}

func (n *simNet) pool(size int64) *pool.DC {
	return pool.NewDC(context.Background(), 5, func() pool.Conn {
		n.conns.Add(1)
		return &simConn{net: n, size: size, ready: make(chan struct{})}
	}, pool.DCOptions{MaxOpenConnections: filePoolSize})
}

func (c *simConn) Run(ctx context.Context) error {
	select {
	case <-time.After(c.net.connect):
		close(c.ready)
	case <-ctx.Done():
	}
	<-ctx.Done()
	return ctx.Err()
}
func (c *simConn) Ping(context.Context) error { return nil }
func (c *simConn) Ready() <-chan struct{}     { return c.ready }

func simByte(pos int64) byte { return byte(pos ^ pos>>8 ^ pos>>17) }

func (c *simConn) Invoke(ctx context.Context, in bin.Encoder, out bin.Decoder) error {
	req := in.(*tg.UploadGetFileRequest)
	n := int(max(0, min(int64(req.Limit), c.size-req.Offset)))
	done := make(chan struct{})
	go func() { // 取消了也照样发完，后面的请求要等
		c.turn.Lock()
		defer c.turn.Unlock()
		c.net.send(n)
		close(done)
	}()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-done:
	}
	b := make([]byte, n)
	for i := range b {
		b[i] = simByte(req.Offset + int64(i))
	}
	out.(*tg.UploadFileBox).File = &tg.UploadFile{Bytes: b}
	return nil
}

// 模拟时所有时间都缩短成 1/10（速度乘以 10）
const simScale = 10

// simulate 同时下 files 个文件，返回每个文件最后 1% 用的时间（没下完是 -1）、总时间、多用的流量（0.2 = 多用两成）。

func simulate(t *testing.T, files int, size int64, rate float64, connect, limit time.Duration) (tails []time.Duration, total time.Duration, waste float64) {
	t.Helper()
	n := &simNet{rate: rate * simScale, connect: connect / simScale}
	dc := n.pool(size)
	defer dc.Close()
	l := newLane(filePoolSize)
	open := func(ctx context.Context, offset, end int64) (io.ReadCloser, error) {
		return &fileReader{ctx: ctx, m: &Manager{}, api: tg.NewClient(dc), loc: &tg.InputDocumentFileLocation{}, size: size, lane: l,
			pos: offset - offset%partAlign, skip: int(offset % partAlign), end: end}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), limit/simScale)
	defer cancel()
	tails = make([]time.Duration, files)
	start := time.Now()
	var wg sync.WaitGroup
	for i := range files {
		wg.Add(1)
		go func() {
			defer wg.Done()
			path := filepath.Join(t.TempDir(), "f.pandl")
			d := engine.New(engine.Options{Path: path, Conns: 8, StallTimeout: 30 * time.Second / simScale},
				func(context.Context, bool) (*engine.Source, error) {
					return &engine.Source{Size: size, MaxConns: connsPerFile, Open: open}, nil
				}, engine.State{})
			stop := make(chan struct{})
			var at99 time.Time
			go func() {
				for {
					select {
					case <-stop:
						return
					case <-time.After(5 * time.Millisecond):
						if at99.IsZero() && d.Downloaded() >= size*99/100 {
							at99 = time.Now()
						}
					}
				}
			}()
			err := d.Run(ctx)
			close(stop)
			if err != nil {
				t.Logf("第 %d 个没下完：%.1f%%，%v", i+1, float64(d.Downloaded())*100/float64(size), err)
				tails[i] = -1
				return
			}
			if !at99.IsZero() {
				tails[i] = time.Since(at99) * simScale
			}
			f, _ := os.Open(path)
			defer f.Close()
			buf, pos := make([]byte, 1<<20), int64(0)
			for {
				k, err := f.Read(buf)
				for j := range k {
					if buf[j] != simByte(pos+int64(j)) {
						t.Errorf("第 %d 个文件在 %d 处内容不对", i+1, pos+int64(j))
						return
					}
				}
				pos += int64(k)
				if err == io.EOF {
					break
				}
			}
			if pos != size {
				t.Errorf("第 %d 个文件大小不对：%d", i+1, pos)
			}
		}()
	}
	wg.Wait()
	total = time.Since(start) * simScale
	return tails, total, float64(n.sent.Load())/float64(size*int64(files)) - 1
}

// 几个大文件同时下、网络慢：2.7.1 及以前每个都会停在最后一点（这条线路上 10 分钟也下不完，流量用掉好几倍，GitHub #28）
func TestSlowLineSeveralFiles(t *testing.T) {
	a, b, c, d := partTimeout, coldTimeout, partSlow, partFast
	partTimeout, coldTimeout, partSlow, partFast = a/simScale, b/simScale, c/simScale, d/simScale
	log.SetOutput(io.Discard)
	t.Cleanup(func() {
		partTimeout, coldTimeout, partSlow, partFast = a, b, c, d
		log.SetOutput(os.Stderr)
	})
	const files, size, rate = 4, 6 << 20, 600 << 10
	ideal := time.Duration(float64(files*size) / rate * float64(time.Second))
	tails, total, waste := simulate(t, files, size, rate, 3*time.Second, 5*time.Minute)
	t.Logf("线路满速要 %v，用了 %v，多用流量 %.0f%%，最后 1%% 各用 %v", ideal.Round(time.Second), total.Round(time.Second), waste*100, tails)
	for i, x := range tails {
		if x < 0 || x > 20*time.Second {
			t.Errorf("第 %d 个文件最后 1%% 用了 %v", i+1, x)
		}
	}
	if total > 2*ideal || waste > 0.5 {
		t.Errorf("太慢或太费流量：%v，多用 %.0f%%", total, waste*100)
	}
}

func TestLaneFirstComeFirstServed(t *testing.T) {
	l := newLane(1)
	gate, order := make(chan struct{}), make(chan int, 10)
	var wg sync.WaitGroup
	for i := range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _, _, _ = laneDo(context.Background(), l, func(context.Context) (int, error) {
				if i == 0 {
					<-gate
				}
				order <- i
				return i, nil
			})
		}()
		time.Sleep(10 * time.Millisecond) // 一个一个排进去
	}
	close(gate)
	wg.Wait()
	for i := range 8 {
		if got := <-order; got != i {
			t.Fatalf("第 %d 个轮到的是 %d", i, got)
		}
	}
}

// 暂停时马上返回，但已经发出去的请求不能取消（连接没连好时取消，gotd 会丢掉那条连接），收完才让出名额
func TestLaneCancelLeavesRequestRunning(t *testing.T) {
	l := newLane(1)
	ctx, cancel := context.WithCancel(context.Background())
	started, finish, end := make(chan struct{}), make(chan struct{}), make(chan error, 1)
	back := make(chan error, 1)
	go func() {
		_, _, _, err := laneDo(ctx, l, func(c context.Context) (int, error) {
			close(started)
			<-finish
			end <- c.Err()
			return 0, nil
		})
		back <- err
	}()
	<-started
	cancel()
	select {
	case err := <-back:
		if !errors.Is(err, context.Canceled) {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("取消以后没有马上返回")
	}
	if _, _, _, err := laneDo(ctx, l, func(context.Context) (int, error) { return 0, errors.New("不该执行") }); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	if len(l.slots) != 1 {
		t.Fatal("请求还没收完，名额不能让出来")
	}
	close(finish)
	if err := <-end; err != nil {
		t.Fatalf("请求被取消了：%v", err)
	}
	if v, _, _, err := laneDo(context.Background(), l, func(context.Context) (int, error) { return 7, nil }); v != 7 || err != nil {
		t.Fatal(v, err)
	}
}

func TestLaneAdapt(t *testing.T) {
	l := newLane(8)
	want := func(size int64) {
		t.Helper()
		if got := l.part.Load(); got != size {
			t.Fatalf("应该是 %d KB，实际 %d KB", size>>10, got>>10)
		}
	}
	l.adapt(partMax, partFast/2, false)
	want(partMax) // 已经最大了
	for range 8 { // 8 条连接同时发现慢：只减一次
		l.adapt(partMax, partSlow+1, false)
	}
	want(partMax / 2)
	l.adapt(partMax, partFast/2, false)
	want(partMax / 2) // 按旧的大小要的，不算
	for range 8 {
		l.adapt(partMax/2, partTimeout, true)
	}
	want(partMax / 8)
	l.adapt(partMax/8, (partFast+partSlow)/2, false)
	want(partMax / 8) // 不快不慢：不动
	l.adapt(4<<10, partFast/2, false)
	want(partMax / 8) // 凑边界的小块很快，说明不了什么
	for range 8 {
		l.adapt(partMax/8, partFast/2, false)
	}
	want(partMax / 4)
	for range 5 {
		l.adapt(int(l.part.Load()), partTimeout, true)
	}
	want(partMin)
}

func TestLaneColdWait(t *testing.T) {
	l := newLane(8)
	w1, d1 := l.begin()
	w2, d2 := l.begin()
	if w1 != coldTimeout || w2 != coldTimeout {
		t.Fatal("还没有连接，要多等一会儿", w1, w2)
	}
	d1(nil)
	d2(nil)
	w1, d1 = l.begin()
	w2, d2 = l.begin()
	w3, d3 := l.begin()
	if w1 != partTimeout || w2 != partTimeout || w3 != coldTimeout {
		t.Fatal("两条连好了，第三条没有", w1, w2, w3)
	}
	d3(nil)
	d2(nil)
	d1(context.DeadlineExceeded)
	if w, _ := l.begin(); w != coldTimeout {
		t.Fatal("没有回应：连接可能断了，下次多等一会儿", w)
	}
}
