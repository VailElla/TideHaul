package queue

import (
	"strings"
	"testing"
	"time"
)

func TestSlowHint(t *testing.T) {
	m := &Manager{}
	j := &job{phase: phaseDownloading}
	now, got := time.Now(), int64(0)
	run := func(seconds int, perSecond int64) {
		for range seconds * 2 {
			now = now.Add(500 * time.Millisecond)
			got += perSecond / 2
			j.slow.sample(got, now, j.phase == phaseDownloading)
		}
	}
	pik, baidu := &Task{Provider: "pikpak"}, &Task{Provider: "baidu"}
	hint := func(tk *Task) bool { return strings.Contains(m.phaseLocked(tk, j), "代理") }
	run(15, 0)
	if hint(pik) {
		t.Fatal("刚开始十几秒不该急着提醒")
	}
	run(10, 3<<10)
	if !hint(pik) || !strings.HasPrefix(m.phaseLocked(pik, j), phaseDownloading) || hint(baidu) {
		t.Fatalf("每秒 3 KB 应该提醒开代理（国内网盘不用）：%q %q", m.phaseLocked(pik, j), m.phaseLocked(baidu, j))
	}
	m.settings.SpeedLimitKB = 10
	if hint(pik) {
		t.Fatal("用户自己限了速，不该提醒")
	}
	m.settings.SpeedLimitKB = 0
	run(41, 2<<20)
	if hint(pik) {
		t.Fatal("快起来以后提醒应该消失")
	}
	run(45, 3<<10)
	j.phase = "正在校验"
	if hint(pik) {
		t.Fatal("校验时不该提醒")
	}
	run(1, 0)
	j.phase = phaseDownloading
	run(5, 0)
	if hint(pik) {
		t.Fatal("重新开始下载要重新计时")
	}
}
