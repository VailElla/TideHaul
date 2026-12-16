package queue

import "time"

const (
	slowWindow = 20 * time.Second
	slowSpeed  = 20 << 10 // 每秒 20 KB
)

// slowMeter 每 slowWindow 看一次这段时间的平均速度，判断是不是慢得离谱。
type slowMeter struct {
	from time.Time
	got  int64
	slow bool
}

// sample 传入累计接收字节数；on 为假（还没开始下、正在校验）时重新计时。
func (s *slowMeter) sample(total int64, now time.Time, on bool) {
	if !on {
		*s = slowMeter{}
		return
	}
	if s.from.IsZero() {
		s.from, s.got = now, total
		return
	}
	if d := now.Sub(s.from); d >= slowWindow {
		s.slow = float64(total-s.got)/d.Seconds() < slowSpeed
		s.from, s.got = now, total
	}
}

// speedMeter 用最近约 3 秒的数据计算平滑后的速度。
type speedMeter struct {
	lastBytes int64
	lastTime  time.Time
	samples   [6]struct {
		bytes int64
		dur   time.Duration
	}
	i, n int
}

// splitLimit 把总限速分给两边：自己下载数据的平台（BT 种子，own）和走引擎的下载（网盘、Telegram，eng）。
// 只有一边在下时全归它；两边都在下时按任务数分，一边用不完的归另一边（它现在的速度由 ownSpeed / engSpeed 给出）。
func splitLimit(total int64, ownTasks, engTasks int, ownSpeed, engSpeed int64) (own, eng int64) {
	if total <= 0 || ownTasks == 0 || engTasks == 0 {
		return total, total
	}
	fair := total * int64(ownTasks) / int64(ownTasks+engTasks)
	return max(fair, total-engSpeed), max(total-fair, total-ownSpeed)
}

// sample 传入累计接收字节数，返回当前速度（字节/秒）。
func (s *speedMeter) sample(total int64, now time.Time) int64 {
	if s.lastTime.IsZero() {
		s.lastBytes, s.lastTime = total, now
		return 0
	}
	s.samples[s.i].bytes = total - s.lastBytes
	s.samples[s.i].dur = now.Sub(s.lastTime)
	s.i = (s.i + 1) % len(s.samples)
	if s.n < len(s.samples) {
		s.n++
	}
	s.lastBytes, s.lastTime = total, now
	var b int64
	var d time.Duration
	for k := 0; k < s.n; k++ {
		b += s.samples[k].bytes
		d += s.samples[k].dur
	}
	if d <= 0 {
		return 0
	}
	return int64(float64(b) / d.Seconds())
}
