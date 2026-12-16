package queue

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"sync/atomic"
	"testing"
	"time"

	"pandl/internal/config"
	"pandl/internal/engine"
)

func TestSplitLimit(t *testing.T) {
	for _, c := range []struct {
		total              int64
		ownTasks, engTasks int
		ownSpeed, engSpeed int64
		own, eng           int64
	}{
		{0, 2, 2, 50, 50, 0, 0},       // 不限速
		{100, 1, 0, 30, 0, 100, 100},  // 只有种子在下
		{100, 0, 3, 0, 80, 100, 100},  // 只有网盘在下
		{100, 1, 1, 50, 50, 50, 50},   // 都跑满：对半
		{100, 1, 3, 25, 75, 25, 75},   // 按任务数分
		{100, 1, 1, 0, 100, 50, 100},  // 种子没有速度：网盘照样能用满
		{100, 1, 1, 90, 10, 90, 50},   // 网盘自己就慢：种子用剩下的
		{100, 1, 1, 100, 100, 50, 50}, // 刚开始两边都以为全归自己：马上收回来
		{1 << 40, 3, 5, 0, 0, 1 << 40, 1 << 40},
	} {
		own, eng := splitLimit(c.total, c.ownTasks, c.engTasks, c.ownSpeed, c.engSpeed)
		if own != c.own || eng != c.eng {
			t.Errorf("%+v → %d %d", c, own, eng)
		}
	}
}

// greedy 模拟一个很快的种子：限多少就下多少。
type greedy struct {
	limit atomic.Int64
	got   atomic.Int64
}

func (g *greedy) SetSpeedLimit(n int64) { g.limit.Store(n) }

func (g *greedy) Resolve(context.Context, json.RawMessage, bool) (*engine.Source, error) {
	return &engine.Source{Size: 1 << 30, FileName: "种子", Fetch: func(ctx context.Context, path string, report func(engine.FetchProgress)) error {
		if err := os.WriteFile(path, nil, 0o644); err != nil {
			return err
		}
		last, sum := time.Now(), 0.0
		for {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(20 * time.Millisecond):
			}
			now := time.Now()
			lim := g.limit.Load()
			if lim <= 0 {
				lim = 20 << 20
			}
			sum += now.Sub(last).Seconds() * float64(lim)
			last = now
			g.got.Store(int64(sum))
			report(engine.FetchProgress{Done: int64(sum), Size: 1 << 30, Received: int64(sum), Peers: 5})
		}
	}}, nil
}

// 种子和网盘同时下：加起来不超过设置的限速，两边都有份；改成不限速马上生效。
func TestSpeedLimitShared(t *testing.T) {
	const total = 4 << 20
	srv := httptest.NewServer(&fileServer{data: randBytes(60 << 20)})
	defer srv.Close()
	m := newManager(t, t.TempDir(), t.TempDir(), newRecorder(), func(s *config.Settings) { s.SpeedLimitKB = total >> 10 })
	defer m.Close()
	g := &greedy{}
	m.Register("folder", g)
	if g.limit.Load() != total {
		t.Fatalf("注册时没有告诉它限速：%d", g.limit.Load())
	}
	if _, err := m.Add(AddRequest{Provider: "folder", Source: json.RawMessage(`{}`), Name: "种子", NameFixed: true, Size: 1 << 30}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(1500 * time.Millisecond)
	if g.limit.Load() != total {
		t.Fatalf("只有种子在下时应该全归它：%d", g.limit.Load())
	}
	web := addURL(t, m, srv.URL+"/a.bin")
	down := func() int64 { v, _ := m.Get(web.ID); return v.Downloaded }
	waitFor(t, "网盘开始下", func() bool { return down() > 0 })
	time.Sleep(4 * time.Second) // 等两边的速度稳定下来
	a0, b0, at := g.got.Load(), down(), time.Now()
	time.Sleep(3 * time.Second)
	sec := time.Since(at).Seconds()
	a, b := float64(g.got.Load()-a0)/sec, float64(down()-b0)/sec
	t.Logf("种子 %.2f MB/s，网盘 %.2f MB/s，限速 %d MB/s", a/(1<<20), b/(1<<20), total>>20)
	if a+b > total*1.35 || a+b < total*0.6 || a < total*0.25 || b < total*0.25 {
		t.Fatal("两边加起来应该接近限速，而且都有份")
	}
	s := m.Settings()
	s.SpeedLimitKB = 0
	if _, err := m.UpdateSettings(s); err != nil {
		t.Fatal(err)
	}
	if g.limit.Load() != 0 || m.limiter.Rate() != 0 {
		t.Fatalf("改成不限速没有马上生效：%d %d", g.limit.Load(), m.limiter.Rate())
	}
}
