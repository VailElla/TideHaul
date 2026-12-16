package pikpak

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"pandl/internal/account"
	"pandl/internal/engine"
	"pandl/internal/share"
)

// 浏览器授权：成功、别的页面冒充、点了取消、去掉了勾、再登录时接着用登记过的编号
func TestLoginBrowser(t *testing.T) {
	c := newCloud(t, false)
	c.noDevice = true
	ctx := context.Background()
	l := c.p.Loginer()
	poll := func(qr account.QRCode) (account.QRState, *account.Account, error) { return l.PollQR(ctx, qr.ID) }
	start := func(registers int) account.QRCode {
		t.Helper()
		qr, err := l.StartQR(ctx)
		if err != nil || qr.Content+qr.Link2 != "" || qr.Link == "" {
			t.Fatalf("开始登录：%v %+v", err, qr)
		}
		if len(c.registers) != registers {
			t.Fatalf("登记了 %d 次，应该是 %d 次", len(c.registers), registers)
		}
		return qr
	}
	qr := start(1)
	if st, _, err := poll(qr); st != account.QRWaiting || err != nil {
		t.Fatalf("还没授权：%v %v", st, err)
	}
	if code, text := c.browser(qr.Link, func(q url.Values) { q.Set("state", "猜的") }); code != 400 || !strings.Contains(text, "不是这次登录") {
		t.Fatalf("冒充的页面：%d %s", code, text)
	}
	if st, _, _ := poll(qr); st != account.QRWaiting {
		t.Fatalf("冒充的页面不该影响登录：%v", st)
	}
	if code, text := c.browser(qr.Link, nil); code != 200 || !strings.Contains(text, "登录成功") {
		t.Fatalf("授权以后：%d %s", code, text)
	}
	st, acc, err := poll(qr)
	if st != account.QRConfirmed || err != nil || acc.Nickname != "so***@example.com" || acc.UID != "me" || acc.IsVIP || acc.Token != c.access ||
		acc.Cookies[keyRefresh] != c.refresh || acc.ExpiresAt != 0 {
		t.Fatalf("登录结果：%v %v %+v", st, err, acc)
	}
	if st, _, _ := poll(qr); st != account.QRExpired {
		t.Fatalf("用过的登录不能再用：%v", st)
	}
	reg := fmt.Sprint(c.registers)
	if !strings.Contains(reg, appName) || strings.Contains(reg, "device_code") || !strings.Contains(reg, "http://127.0.0.1:") {
		t.Fatalf("登记的内容：%s", reg)
	}

	// 再登录一次：登记过的编号接着用
	qr = start(1)
	if _, text := c.browser(qr.Link, func(q url.Values) { q.Del("code"); q.Set("error", "access_denied") }); !strings.Contains(text, "没有登录成功") {
		t.Fatalf("点了取消：%s", text)
	}
	if st, _, err := poll(qr); st != account.QRRejected || err == nil || !strings.Contains(err.Error(), "取消") {
		t.Fatalf("点了取消：%v %v", st, err)
	}

	// 点了取消、少勾了一项，编号都还是好的，接着用
	c.scope = []any{"openid", "account"}
	qr = start(1)
	if _, text := c.browser(qr.Link, nil); !strings.Contains(text, "管理文件") {
		t.Fatalf("去掉了「管理文件」：%s", text)
	}
	if st, _, err := poll(qr); st != account.QRRejected || !errors.Is(err, errNoManage) {
		t.Fatalf("去掉了「管理文件」：%v %v", st, err)
	}

	// 上次打开授权页以后就没有下文了（也许是 PikPak 不认这个编号了）：重新登记
	start(1)
	c.scope = "openid" // 看不出给了哪些权限时照样登录；会员
	c.vip = map[string]any{"status": "ok", "type": "platinum", "expire": time.Now().AddDate(1, 0, 0).Format(time.RFC3339)}
	qr = start(2)
	c.browser(qr.Link, nil)
	if st, acc, err := poll(qr); st != account.QRConfirmed || err != nil || !acc.IsVIP || !strings.Contains(acc.VIP, "会员（") {
		t.Fatalf("会员登录：%v %v %+v", st, err, acc)
	}
}

// 短码：别的设备上授权；PikPak 让慢一点就慢一点；用不了时还能用浏览器
func TestLoginCode(t *testing.T) {
	c := newCloud(t, false)
	ctx := context.Background()
	l := c.p.Loginer()
	var qr account.QRCode
	start := func() {
		t.Helper()
		var err error
		if qr, err = l.StartQR(ctx); err != nil {
			t.Fatal(err)
		}
	}
	ask := func() (account.QRState, *account.Account, error) {
		l.cur.next = time.Time{}
		return l.PollQR(ctx, qr.ID)
	}
	start()
	u, _ := url.Parse(qr.Content)
	if q := u.Query(); qr.Content != qr.Link2 || u.Host != "mypikpak.com" || q.Get("user_code") != "ABCD" || q.Get("client_id") != "app1" || q.Get("scope") != authScope {
		t.Fatalf("二维码的内容：%s", qr.Content)
	}
	if st, _, err := l.PollQR(ctx, qr.ID); st != account.QRWaiting || err != nil || c.asks != 0 {
		t.Fatalf("没到时间不能问：%v %v %d", st, err, c.asks)
	}
	if st, _, err := ask(); st != account.QRWaiting || err != nil || c.asks != 1 {
		t.Fatalf("还没授权：%v %v %d", st, err, c.asks)
	}
	c.device = "slow_down"
	before := l.cur.every
	if st, _, _ := ask(); st != account.QRWaiting || l.cur.every != before+5*time.Second {
		t.Fatalf("应该慢一点：%v %v", st, l.cur.every)
	}
	c.device = "expired_token" // 短码用不了了：等浏览器那边
	if st, _, err := ask(); st != account.QRWaiting || err != nil || l.cur.code != "" {
		t.Fatalf("短码过期：%v %v", st, err)
	}
	if _, text := c.browser(qr.Link, nil); !strings.Contains(text, "登录成功") {
		t.Fatalf("浏览器：%s", text)
	}
	if st, _, err := l.PollQR(ctx, qr.ID); st != account.QRConfirmed || err != nil {
		t.Fatalf("浏览器登录后：%v %v", st, err)
	}
	c.device = "ok"
	start()
	if st, acc, err := ask(); st != account.QRConfirmed || err != nil || acc.Token != c.access {
		t.Fatalf("短码登录：%v %v %+v", st, err, acc)
	}
	c.device = "access_denied"
	start()
	if st, _, err := ask(); st != account.QRRejected || !strings.Contains(err.Error(), "取消") {
		t.Fatalf("短码取消：%v %v", st, err)
	}
	// 只认 https 的网址
	if s := (device{Code: "c", User: "u", URI: "javascript:alert(1)"}).link(app{}); s != "" {
		t.Fatalf("不能打开的网址：%s", s)
	}
}

// 过期：本机端口要关掉；换一次登录时旧的不能再用
func TestLoginExpired(t *testing.T) {
	c := newCloud(t, false)
	ctx := context.Background()
	l := c.p.Loginer()
	first, err := l.StartQR(ctx)
	if err != nil {
		t.Fatal(err)
	}
	old := loginTTL
	loginTTL = 30 * time.Millisecond
	defer func() { loginTTL = old }()
	qr, err := l.StartQR(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if st, _, _ := l.PollQR(ctx, first.ID); st != account.QRExpired {
		t.Fatalf("换了一次登录，旧的还能用：%v", st)
	}
	time.Sleep(80 * time.Millisecond)
	if st, _, err := l.PollQR(ctx, qr.ID); st != account.QRExpired || err != nil {
		t.Fatalf("过期：%v %v", st, err)
	}
	u, _ := url.Parse(qr.Link)
	if resp, err := http.Get(u.Query().Get("redirect_uri")); err == nil { //nolint:noctx // 测试
		resp.Body.Close()
		t.Fatal("过期以后本机端口应该关掉")
	}
	if _, err := l.LoginToken(ctx, "x"); err == nil {
		t.Fatal("PikPak 没有能粘贴的凭证")
	}
}

// 令牌到期：几个任务一起来只换一次，暂停也不能把新令牌弄丢；被收回授权时说清楚
func TestRenew(t *testing.T) {
	c := newCloud(t, true)
	cl := c.p.c
	ctx := context.Background()
	expire := func() {
		acc, _ := c.store.Get(share.PikPak)
		acc.Cookies[keyUntil] = fmt.Sprint(time.Now().Unix() + 30)
		_ = c.store.Put(acc)
	}
	expire()
	var wg sync.WaitGroup
	for range 5 {
		wg.Go(func() {
			if _, err := cl.space(ctx); err != nil {
				t.Errorf("换令牌：%v", err)
			}
		})
	}
	wg.Wait()
	if c.renews != 1 {
		t.Fatalf("应该只换一次：%d", c.renews)
	}
	// 服务器先不认了（还没到时间）：也换一次新的再试
	c.mu.Lock()
	c.access = "别的地方登录把它顶掉了"
	c.mu.Unlock()
	if _, err := cl.space(ctx); err != nil || c.renews != 2 {
		t.Fatalf("令牌被拒后没有换新的：%v %d", err, c.renews)
	}
	// 换到一半时任务被暂停：新令牌照样存下来
	expire()
	paused, cancel := context.WithCancel(ctx)
	time.AfterFunc(5*time.Millisecond, cancel)
	_, _ = cl.space(paused)
	acc, _ := c.store.Get(share.PikPak)
	if c.renews != 3 || acc.Token != c.access || acc.Cookies[keyRefresh] != c.refresh {
		t.Fatalf("新令牌丢了：%+v，服务器上是 %s %s", acc, c.access, c.refresh)
	}
	if acc.Nickname != "小明" || acc.Cookies[keyApp] != "app1" {
		t.Fatalf("别的信息不能丢：%+v", acc)
	}
	// 用户在 PikPak 里收回了授权
	c.mu.Lock()
	c.refresh = "收回了"
	c.mu.Unlock()
	expire()
	if _, err := cl.space(ctx); !errors.Is(err, account.ErrExpired) || !engine.IsPermanent(err) || !strings.Contains(err.Error(), "PikPak 登录已失效") {
		t.Fatalf("授权被收回：%v", err)
	}
	if _, err := c.p.Loginer().Check(ctx, acc); !errors.Is(err, account.ErrExpired) {
		t.Fatalf("检查登录：%v", err)
	}
}

// 换令牌时用户正好退出了登录：不能把账号又存回去
func TestRenewWhileLoggingOut(t *testing.T) {
	c := newCloud(t, true)
	acc, _ := c.store.Get(share.PikPak)
	acc.Cookies[keyUntil] = "1"
	_ = c.store.Put(acc)
	time.AfterFunc(8*time.Millisecond, func() { _ = c.store.Delete(share.PikPak) })
	_, err := c.p.c.space(context.Background())
	if _, ok := c.store.Get(share.PikPak); ok || err == nil {
		t.Fatalf("退出登录后账号又回来了：%v", err)
	}
}

// 换令牌被拒：PikPak 明确说登录不能用了才算失效。要验证码、太频繁、不让用、服务器忙都不算（算错了用户要白登录一次）
func TestRenewRefusedKinds(t *testing.T) {
	for _, one := range []struct {
		code int
		kind string
		gone bool
	}{{400, "invalid_grant", true}, {401, "invalid_client", true}, {401, "unauthenticated", true}, {400, "captcha_invalid", false},
		{403, "permission_denied", false}, {400, "aborted", false}, {409, "conflict", false}, {429, "resource_exhausted", false}, {503, "unavailable", false}} {
		t.Run(one.kind, func(t *testing.T) {
			c := newCloud(t, true)
			acc, _ := c.store.Get(share.PikPak)
			acc.Cookies[keyUntil] = "1"
			_ = c.store.Put(acc)
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { refuse(w, one.code, one.kind) }))
			defer srv.Close()
			userHosts = []string{srv.URL} // newFake 会改回去
			if _, err := c.p.Loginer().Check(context.Background(), acc); err == nil || errors.Is(err, account.ErrExpired) != one.gone {
				t.Fatalf("算不算失效：%v", err)
			}
		})
	}
}

// 退出软件时正在换令牌：等它换完、存好；PikPak 半天不回答时不能一直等。之后不再开始换（换了也来不及存）
func TestLeaveWhileRenewing(t *testing.T) {
	for _, stuck := range []bool{false, true} {
		t.Run(fmt.Sprint("不回答=", stuck), func(t *testing.T) {
			c := newCloud(t, true)
			expire := func() {
				acc, _ := c.store.Get(share.PikPak)
				acc.Cookies[keyUntil] = "1"
				_ = c.store.Put(acc)
			}
			expire()
			asked, goOn := make(chan struct{}), make(chan struct{})
			original := c.srv.Config.Handler
			c.srv.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/v1/auth/token" {
					close(asked)
					<-goOn
				}
				original.ServeHTTP(w, r)
			})
			ctx, cancel := context.WithCancel(context.Background())
			done := make(chan error, 1)
			go func() { _, err := c.p.c.bearer(ctx, ""); done <- err }()
			<-asked
			t0 := time.Now()
			saved := c.p.Leave(300 * time.Millisecond)
			cancel() // 软件退出时在跑的都会取消
			if stuck {
				defer close(goOn)
			} else {
				time.AfterFunc(100*time.Millisecond, func() { close(goOn) })
			}
			saved()
			d, err := time.Since(t0), <-done
			acc, _ := c.store.Get(share.PikPak)
			if !stuck && (err != nil || acc.Token != c.access || acc.Cookies[keyRefresh] != c.refresh || c.renews != 1) {
				t.Fatalf("新令牌没存下来：%v %+v", err, acc)
			}
			if stuck && (err == nil || errors.Is(err, account.ErrExpired) || d < 250*time.Millisecond || d > 3*time.Second) {
				t.Fatalf("不回答时等了 %v：%v", d, err)
			}
			expire()
			if _, err := c.p.c.bearer(context.Background(), ""); err == nil || errors.Is(err, account.ErrExpired) {
				t.Fatalf("要退出了不该再换：%v", err)
			}
		})
	}
}

// 检查旧账号的时候用户登录了另一个账号：不能存成旧名字配新令牌
func TestCheckWhileSwitching(t *testing.T) {
	c := newCloud(t, true)
	used, _ := c.store.Get(share.PikPak)
	original := c.srv.Config.Handler
	c.srv.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/user/me" {
			_ = c.store.Put(tokens{Access: "新令牌", Refresh: "新的", Expires: 7200}.put(
				account.Account{Provider: share.PikPak, UID: "别人", Nickname: "别人"}, app{id: "app1", secret: "s1"}))
		}
		original.ServeHTTP(w, r)
	})
	got, err := c.p.Loginer().Check(context.Background(), used)
	if err == nil {
		err = c.store.Refresh(used, got) // core 就是这么存的
	}
	if a, _ := c.store.Get(share.PikPak); err != nil || a.UID != "别人" || a.Nickname != "别人" || a.Token != "新令牌" {
		t.Fatalf("两个账号混在一起了：%v %+v", err, a)
	}
}

// 检查登录：更新名字和会员；令牌被顶掉时换新的，返回的也要是新的
func TestCheck(t *testing.T) {
	c := newCloud(t, true)
	ctx := context.Background()
	c.vip = map[string]any{"status": "ok", "type": "platinum", "expire": time.Now().AddDate(0, 1, 0).Format(time.RFC3339)}
	acc, _ := c.store.Get(share.PikPak)
	got, err := c.p.Loginer().Check(ctx, acc)
	if err != nil || !got.IsVIP || got.Nickname != "so***@example.com" || got.Token != c.access {
		t.Fatalf("检查：%v %+v", err, got)
	}
	c.mu.Lock()
	c.access = "x"
	c.mu.Unlock()
	got, err = c.p.Loginer().Check(ctx, acc)
	if err != nil || got.Token != c.access || got.Cookies[keyRefresh] != c.refresh {
		t.Fatalf("检查时换令牌：%v %+v", err, got)
	}
}
