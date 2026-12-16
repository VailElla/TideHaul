package engine

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

// 国外网盘走界面给的代理（改了马上生效），国内网盘不受影响
func TestAbroadProxy(t *testing.T) {
	t.Cleanup(func() { abroadProxy.Store(nil) })
	for _, k := range []string{"HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"} {
		t.Setenv(k, "")
	}
	which := func(f func(*http.Request) (*url.URL, error), u string) string {
		r, _ := http.NewRequest(http.MethodGet, u, nil)
		p, err := f(r)
		if err != nil {
			t.Fatal(err)
		}
		if p == nil {
			return ""
		}
		return p.String()
	}
	f, err := proxyFor("10.0.0.1:1")
	if err != nil {
		t.Fatal(err)
	}
	const pk, mega, baidu = "https://dl-z01a-0053.mypikpak.com/x", "https://gfs1.userstorage.mega.co.nz/x", "https://d.pcs.baidu.com/x"
	if a, b := which(f, pk), which(f, baidu); a != "http://10.0.0.1:1" || b != "http://10.0.0.1:1" {
		t.Fatal("没设过国外代理时应该和别的一样：", a, b)
	}
	_ = SetAbroadProxy("127.0.0.1:7890")
	if a, b, c := which(f, pk), which(f, mega), which(f, baidu); a != "http://127.0.0.1:7890" || b != a || c != "http://10.0.0.1:1" {
		t.Fatal("代理不对：", a, b, c)
	}
	_ = SetAbroadProxy("socks5://127.0.0.1:1080")
	if a := which(f, pk); a != "socks5://127.0.0.1:1080" {
		t.Fatal("换代理没有马上生效：", a)
	}
	_ = SetAbroadProxy("")
	if a := which(f, pk); a != "" {
		t.Fatal("空应该直连：", a)
	}
	for host, want := range map[string]string{"mega.nz": "Mega", "g.api.mega.co.nz": "Mega", "api-drive.mypikpak.net": "PikPak", "notmega.nz": "", "pan.quark.cn": ""} {
		if got := abroadSite(host); got != want {
			t.Errorf("%s → %q，应该是 %q", host, got, want)
		}
	}
}

// 代理真的被用上：请求国外网盘的地址，到了假代理那里
func TestAbroadProxyUsed(t *testing.T) {
	t.Cleanup(func() { abroadProxy.Store(nil) })
	var got string
	px := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { got = r.URL.String() }))
	defer px.Close()
	c, err := NewAPIClient("")
	if err != nil {
		t.Fatal(err)
	}
	_ = SetAbroadProxy(px.URL)
	resp, err := c.Get("http://api-drive.mypikpak.com/drive/v1/share")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if got != "http://api-drive.mypikpak.com/drive/v1/share" {
		t.Fatalf("代理收到的是 %q", got)
	}
}

func TestFriendly(t *testing.T) {
	get := func(u string, err error) error {
		return fmt.Errorf("连续重试 10 次仍失败：%w", &url.Error{Op: "Get", URL: u, Err: err})
	}
	dial := &net.OpError{Op: "dial", Net: "tcp", Err: errors.New("connectex: No connection could be made")}
	cases := []struct {
		name string
		err  error
		want string
	}{
		{"国外网盘", get("https://g.api.mega.co.nz/cs", dial), "连不上 Mega：这个网站在国内要开代理"},
		{"代理没开", get("https://api-drive.mypikpak.com/x", &net.OpError{Op: "proxyconnect", Net: "tcp", Err: dial}), "代理连不上"},
		{"域名解析不了", get("https://pan.baidu.com/x", &net.OpError{Op: "dial", Err: &net.DNSError{Err: "no such host", Name: "pan.baidu.com"}}), "网络不通（找不到 pan.baidu.com）"},
		{"超时", get("https://pan.quark.cn/x", context.DeadlineExceeded), "连接 pan.quark.cn 超时"},
		{"其它", get("https://pan.baidu.com/x?key=1", dial), "连接 pan.baidu.com 出错，请检查网络后重试（connectex: No connection could be made）"},
	}
	for _, c := range cases {
		got := Friendly(c.err)
		if !strings.Contains(got.Error(), c.want) || !errors.Is(got, c.err) || Friendly(got) != got {
			t.Errorf("%s：%v", c.name, got)
		}
	}
	for _, err := range []error{nil, errors.New("提取码错误"), &HTTPError{Code: 500}, get("https://a.com", context.Canceled)} {
		if got := Friendly(err); got != err {
			t.Errorf("不该改：%v → %v", err, got)
		}
	}
	// 真的连一次没人听的端口
	dead := httptest.NewServer(nil)
	dead.Close()
	c, _ := NewAPIClient("")
	c.Timeout = 5 * time.Second
	_, err := c.Get(dead.URL)
	if got := Friendly(err); got == nil || strings.Contains(got.Error(), "dial tcp") || !strings.HasPrefix(got.Error(), "连接 127.0.0.1") {
		t.Errorf("真实错误：%v", got)
	}
}
