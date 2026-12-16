package telegram

import (
	"context"
	"sync"
	"sync/atomic"
	"time"

	"github.com/gotd/td/tgerr"
)

// 一个请求最多等多久，从真的发出去算起（排队的时间不算）。测试里会改小。
var (
	partTimeout = 20 * time.Second // 网络里有「半死」的连接时请求会一直没有回音，超时后换一个请求重试
	coldTimeout = time.Minute      // 这次可能要先新建一条连接（连上、交换密钥），多等一会儿
)

// 读一块用的时间比 partSlow 长，下次就少要一点：断了少白收，而且 gotd 隔 5 秒没有回音会把请求再发一遍；
// 比 partFast 短就多要一点。测试里会改小。
var (
	partSlow = 4 * time.Second
	partFast = 1200 * time.Millisecond
)

// lane 是通往一个数据中心的下载通道：同时最多 filePoolSize 个请求，别的在这里排队，先来先得。
//
// 不能直接交给 gotd 的连接池排队（2.7.1 及以前是这样，GitHub #28：几个大文件一起下，停在 99% 很久）：
//   - 它从等着的请求里随便挑一个：快下完的文件只剩一两个请求，别的文件有十几个，半天轮不到；
//   - 等的时间也算进超时：网络慢时大家轮流超时，收到一半的都白费；
//   - 连接还没连好时取消请求，那条连接就丢了（占着名额，不会再用），丢满以后什么都下不动。
type lane struct {
	slots chan struct{} // 往里放一个 = 占一个名额（Go 的通道先等的先放进去）
	part  atomic.Int64  // 现在一次要多大一块（字节）

	mu     sync.Mutex
	flying int // 正在进行的请求数
	ready  int // 大概有几条连好的连接：同时进行的请求超过它，就可能要新建连接
}

// lane 返回某个数据中心的通道。
func (m *Manager) lane(dc int) *lane {
	m.laneMu.Lock()
	defer m.laneMu.Unlock()
	l := m.lanes[dc]
	if l == nil {
		l = newLane(filePoolSize)
		if m.lanes == nil {
			m.lanes = map[int]*lane{}
		}
		m.lanes[dc] = l
	}
	return l
}

func newLane(size int) *lane {
	l := &lane{slots: make(chan struct{}, size)}
	l.part.Store(partMax)
	return l
}

// begin 登记一个刚开始的请求，返回最多等多久；done 在它结束时调用。
func (l *lane) begin() (wait time.Duration, done func(error)) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.flying++
	n := l.flying
	wait = partTimeout
	if n > l.ready {
		wait = coldTimeout
	}
	return wait, func(err error) {
		l.mu.Lock()
		defer l.mu.Unlock()
		l.flying--
		if _, answered := tgerr.As(err); err == nil || answered {
			l.ready = max(l.ready, n)
		} else {
			l.ready = 0 // 可能断了几条：下次多等一会儿
		}
	}
}

// adapt 按读这一块用的时间，调整下次一块要多大。
func (l *lane) adapt(limit int, took time.Duration, timedOut bool) {
	cur, next := l.part.Load(), int64(limit)
	switch {
	case timedOut:
		next /= 4
	case took > partSlow:
		next /= 2
	case took < partFast && next == cur:
		next *= 2
	default:
		return
	}
	next = min(max(next, partMin), partMax)
	// 几条连接同时发现慢：各自按自己那块的大小算，不会连着减好几次
	if bigger := !timedOut && took < partFast; bigger == (next > cur) && next != cur {
		l.part.CompareAndSwap(cur, next)
	}
}

// laneDo 排队，轮到了就执行 fn。took 是 fn 用的时间；cold 表示这次可能包含了新建连接的时间。
//
// ctx 取消（暂停、删除任务）时马上返回，但已经发出去的请求让它自己收完，收完才让出名额：
// Telegram 已经在发的数据停不下来（流量一样要用，下一个请求也得等它发完），连接没连好时取消还会丢掉那条连接。
func laneDo[T any](ctx context.Context, l *lane, fn func(context.Context) (T, error)) (res T, took time.Duration, cold bool, err error) {
	select {
	case l.slots <- struct{}{}:
	case <-ctx.Done():
		return res, 0, false, ctx.Err()
	}
	if err := ctx.Err(); err != nil { // 正好同时轮到：不用再发了
		<-l.slots
		return res, 0, false, err
	}
	type result struct {
		v    T
		took time.Duration
		err  error
	}
	wait, done := l.begin()
	ch := make(chan result, 1)
	go func() {
		c, cancel := context.WithTimeout(context.WithoutCancel(ctx), wait)
		defer cancel()
		start := time.Now()
		v, err := fn(c)
		done(err)
		<-l.slots
		ch <- result{v, time.Since(start), err}
	}()
	select {
	case r := <-ch:
		return r.v, r.took, wait != partTimeout, r.err
	case <-ctx.Done():
		return res, 0, false, ctx.Err()
	}
}
