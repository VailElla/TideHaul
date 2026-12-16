package core

import (
	"context"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"

	"pandl/internal/account"
	"pandl/internal/share"
)

// scriptLogin 是按剧本走的假登录。
type scriptLogin struct {
	qr    account.QRCode
	state account.QRState
	acc   *account.Account
	err   error
}

func (*scriptLogin) Provider() string { return share.PikPak }
func (l *scriptLogin) StartQR(context.Context) (account.QRCode, error) {
	return l.qr, nil
}
func (l *scriptLogin) PollQR(context.Context, string) (account.QRState, *account.Account, error) {
	return l.state, l.acc, l.err
}
func (*scriptLogin) LoginToken(context.Context, string) (*account.Account, error) {
	return nil, errors.New("没有")
}
func (*scriptLogin) Check(_ context.Context, a account.Account) (account.Account, error) {
	return a, nil
}

// 在浏览器里登录的网盘（PikPak）：没有二维码时不给图片；没登录成时带上原因；登录成功后保存账号
func TestBrowserLogin(t *testing.T) {
	c, _ := newTestCore(t)
	ctx := context.Background()
	if v := c.view(share.PikPak); !v.CanLogin || v.LoggedIn {
		t.Fatalf("PikPak 应该能登录：%+v", v)
	}
	l := &scriptLogin{qr: account.QRCode{ID: "1", Link: "https://example.com/auth", Hint: "去浏览器"}, state: account.QRWaiting}
	c.loginers[share.PikPak] = l
	v, err := c.StartQRLogin(ctx, share.PikPak)
	if err != nil || v.Image != "" || v.Link != "https://example.com/auth" || v.Hint != "去浏览器" {
		t.Fatalf("开始登录：%v %+v", err, v)
	}
	l.qr.Content, l.qr.Link2 = "https://example.com/code", "https://example.com/code"
	if v, err = c.StartQRLogin(ctx, share.PikPak); err != nil || !strings.HasPrefix(v.Image, "data:image/png;base64,") || v.Link2 != l.qr.Link2 {
		t.Fatalf("有短码时要有二维码：%v %+v", err, v)
	}
	poll := func() (QRPoll, error) { return c.PollQRLogin(ctx, share.PikPak, "1") }
	if p, err := poll(); err != nil || p.State != "waiting" || p.Message != "" {
		t.Fatalf("等着：%v %+v", err, p)
	}
	l.err = errors.New("断网")
	if _, err := poll(); err == nil {
		t.Fatal("没查到时应该报错，界面会接着查")
	}
	l.state, l.err = account.QRRejected, errors.New("在授权页上点了取消")
	if p, err := poll(); err != nil || p.State != "rejected" || p.Message != "在授权页上点了取消" || c.view(share.PikPak).LoggedIn {
		t.Fatalf("取消：%v %+v", err, p)
	}
	l.err = nil
	if p, err := poll(); err != nil || p.State != "rejected" || p.Message != "" {
		t.Fatalf("没写原因：%v %+v", err, p)
	}
	l.state, l.acc = account.QRConfirmed, &account.Account{Provider: share.PikPak, UID: "me", Nickname: "ab***@example.com", Token: "t"}
	p, err := poll()
	if err != nil || p.Account == nil || !p.Account.LoggedIn || p.Account.Nickname != "ab***@example.com" || !c.view(share.PikPak).LoggedIn {
		t.Fatalf("登录成功：%v %+v", err, p)
	}
	// 本软件在 PikPak 登记的编号也存在账号文件里：不能当成一个账号显示出来
	_ = c.accounts.Put(account.Account{Provider: share.PikPak + ".app", UID: "x"})
	if n := len(c.Accounts()); n != len(accountProviders) {
		t.Fatalf("账号列表有 %d 个", n)
	}
}

// checkLogin 是能控制「登录还有没有效」的假登录。
type checkLogin struct {
	scriptLogin
	mu    sync.Mutex
	calls int
	check func(a account.Account) (account.Account, error)
}

func (*checkLogin) Provider() string { return share.Pan123 }
func (l *checkLogin) Check(_ context.Context, a account.Account) (account.Account, error) {
	l.mu.Lock()
	l.calls++
	f := l.check
	l.mu.Unlock()
	return f(a)
}
func (l *checkLogin) set(f func(a account.Account) (account.Account, error)) {
	l.mu.Lock()
	l.check = f
	l.mu.Unlock()
}
func (l *checkLogin) count() int { l.mu.Lock(); defer l.mu.Unlock(); return l.calls }

var (
	loginOK   = func(a account.Account) (account.Account, error) { a.Nickname = "新名字"; return a, nil }
	loginGone = func(a account.Account) (account.Account, error) { return a, account.ErrExpired }
)

// 问网盘登录还有没有效：失效了账号留着、标出来；10 分钟内不重复问；没问到不能当成失效
func TestRefreshAccount(t *testing.T) {
	c, _ := newTestCore(t)
	ctx := context.Background()
	l := &checkLogin{check: loginOK}
	c.loginers[share.Pan123] = l
	if _, err := c.RefreshAccount(ctx, share.Pan123, false); err == nil {
		t.Fatal("没登录时应该报错")
	}
	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Nickname: "旧名字", Token: "1"})
	if v := c.view(share.Pan123); !v.LoggedIn || v.Checked || v.Expired {
		t.Fatalf("还没问过：%+v", v)
	}
	l.set(func(a account.Account) (account.Account, error) { return a, errors.New("断网") })
	if v, err := c.RefreshAccount(ctx, share.Pan123, false); err == nil || v.Expired || v.Checked || !v.LoggedIn {
		t.Fatalf("断网时没问到，不能说失效也不能说有效：%+v %v", v, err)
	}
	l.set(loginOK)
	v, err := c.RefreshAccount(ctx, share.Pan123, false)
	if err != nil || !v.Checked || v.Expired || v.Nickname != "新名字" {
		t.Fatalf("有效：%+v %v", v, err)
	}
	n := l.count()
	l.set(loginGone)
	if v, _ = c.RefreshAccount(ctx, share.Pan123, false); v.Expired || l.count() != n {
		t.Fatal("10 分钟内问过的不该再问")
	}
	v, err = c.RefreshAccount(ctx, share.Pan123, true)
	if err != nil || !v.Expired || !v.LoggedIn || v.Nickname != "新名字" || l.count() != n+1 {
		t.Fatalf("失效了：账号要留着、标出来，不算错误：%+v %v", v, err)
	}
	// 重新登录以后马上就是有效的，不用再问
	if _, err = c.LoginWithToken(ctx, share.Pan123, "x"); err == nil {
		t.Fatal("假登录的 LoginToken 应该报错")
	}
	l.scriptLogin.state, l.scriptLogin.acc = account.QRConfirmed, &account.Account{Provider: share.Pan123, Token: "2"}
	if p, err := c.PollQRLogin(ctx, share.Pan123, "1"); err != nil || p.Account == nil || p.Account.Expired || !p.Account.Checked {
		t.Fatalf("重新登录：%+v %v", p, err)
	}
	if _ = c.Logout(share.Pan123); c.view(share.Pan123).Checked || c.view(share.Pan123).LoggedIn {
		t.Fatal("退出登录以后什么都不该留着")
	}
}

// 标成失效以后会拦住下载，所以不能 10 分钟都认这个结果：隔 30 秒重新打开分享或设置页就再问一次
func TestExpiredAskedAgainSoon(t *testing.T) {
	c, _ := newTestCore(t)
	ctx := context.Background()
	l := &checkLogin{check: loginGone}
	c.loginers[share.Pan123] = l
	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Token: "1"})
	if v, err := c.RefreshAccount(ctx, share.Pan123, false); err != nil || !v.Expired {
		t.Fatalf("失效了：%+v %v", v, err)
	}
	l.set(loginOK)
	if v, _ := c.RefreshAccount(ctx, share.Pan123, false); !v.Expired || l.count() != 1 {
		t.Fatal("刚问过的不该马上又问")
	}
	ago := func(d time.Duration) { c.setAsked(share.Pan123, time.Now().Add(-d)) }
	ago(expiredTTL + time.Second)
	if v, err := c.RefreshAccount(ctx, share.Pan123, false); err != nil || v.Expired || l.count() != 2 {
		t.Fatalf("过一会儿要再问，问到有效就恢复：%+v %v", v, err)
	}
	ago(expiredTTL + time.Second)
	if _, _ = c.RefreshAccount(ctx, share.Pan123, false); l.count() != 2 {
		t.Fatal("有效的 10 分钟内不用再问")
	}
}

// 下载时网盘说登录失效了：再问一次才算数。一批任务一起失败时只问一次；已经重新登录了的不受影响
func TestLoginRefused(t *testing.T) {
	c, _ := newTestCore(t)
	slow := make(chan struct{})
	l := &checkLogin{check: func(a account.Account) (account.Account, error) { <-slow; return a, account.ErrExpired }}
	c.loginers[share.Pan123] = l
	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Token: "1"})
	var wg sync.WaitGroup
	for range 20 {
		wg.Add(1)
		go func() { defer wg.Done(); c.loginRefused(share.Pan123) }()
	}
	for l.count() == 0 {
		time.Sleep(time.Millisecond)
	}
	time.Sleep(50 * time.Millisecond) // 让其余的都来碰一下锁
	close(slow)
	wg.Wait()
	if n := l.count(); n != 1 || !c.view(share.Pan123).Expired {
		t.Fatalf("20 个任务一起失败：问了 %d 次，失效=%v", n, c.view(share.Pan123).Expired)
	}
	c.loginRefused(share.Pan123)
	if l.count() != 1 {
		t.Fatal("已经知道失效了，不用再问")
	}
	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Token: "2"}) // 重新登录了，旧任务这时候才报失效
	l.set(loginOK)
	if c.loginRefused(share.Pan123); c.view(share.Pan123).Expired {
		t.Fatal("新登录是好的，不能标成失效")
	}
	c.loginRefused("没有这个网盘") // 不能崩
}

// loginProvider 是要登录的假网盘：提示跟着账号的失效标记走（和真的几个一样）。
type loginProvider struct{ c *Core }

func (loginProvider) ID() string { return share.Pan123 }
func (p loginProvider) Open(context.Context, share.Link, string) (share.Session, error) {
	return loginSession{c: p.c}, nil
}

type loginSession struct {
	fakeSession
	c *Core
}

func (s loginSession) DownloadNote() string {
	if s.c.accounts.Expired(share.Pan123) {
		return "失效了"
	}
	return ""
}

// 打开分享时顺便问一下登录：失效了卡片上直接说；网盘半天不回答时不能一直等着
func TestOpenShareAsksLogin(t *testing.T) {
	c, _ := newTestCore(t)
	c.interactive = true
	c.providers[share.Pan123] = loginProvider{c}
	l := &checkLogin{check: loginGone}
	c.loginers[share.Pan123] = l
	link := share.Link{Provider: share.Pan123, ID: "x"}
	ctx := context.Background()
	if r, err := c.OpenShare(ctx, link, ""); err != nil || r.DownloadNote != "" || l.count() != 0 {
		t.Fatalf("没登录时不用问：%+v %v", r, err)
	}
	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Token: "1"})
	if r, err := c.OpenShare(ctx, link, ""); err != nil || r.DownloadNote != "失效了" || l.count() != 1 {
		t.Fatalf("失效了要马上说：%+v %v", r, err)
	}
	if _, err := c.OpenShare(ctx, link, ""); err != nil || l.count() != 1 {
		t.Fatalf("刚问过，不用再问（问了 %d 次）", l.count())
	}

	_ = c.accounts.Put(account.Account{Provider: share.Pan123, Token: "2"})
	c.setAsked(share.Pan123, time.Time{})
	stuck := make(chan struct{})
	defer close(stuck)
	l.set(func(a account.Account) (account.Account, error) { <-stuck; return a, nil })
	t0 := time.Now()
	if r, err := c.OpenShare(ctx, link, ""); err != nil || r.DownloadNote != "" {
		t.Fatalf("没等到回答：照常打开：%+v %v", r, err)
	}
	if d := time.Since(t0); d < askWait || d > askWait+3*time.Second {
		t.Fatalf("最多等 %v，实际 %v", askWait, d)
	}

	c.interactive = false // 命令行不问
	c.providers[share.Pan123] = loginProvider{c}
	if c.askWhileOpening(share.Pan123) != nil {
		t.Fatal("命令行不用问")
	}
}
