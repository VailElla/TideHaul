// Package pikpak 处理 PikPak 分享链接：校验密码、列出文件、拿原文件的下载地址。
//
// 打开分享、列文件都不用登录；图片、音频和两分钟以内的视频也能直接拿到原文件的地址（视频是网页播放器的「Original」那一档，
// 和上传的文件逐字节一样，下完用 PikPak 自己的 GCID 校验）。再长的视频 PikPak 只给没登录的人前面一部分，别的文件不管多小
// 都不给地址（实测 5 KB 的字幕也不给）：要登录、先转存到自己的网盘才能下全（login.go、transfer.go）。
package pikpak

import (
	"bytes"
	"context"
	"crypto/md5"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"pandl/internal/account"
	"pandl/internal/engine"
)

// 接口地址（测试时替换）。.net 是官方的备用域名，.com 连不上时换它。
var (
	driveHosts = []string{"https://api-drive.mypikpak.com", "https://api-drive.mypikpak.net"}
	userHosts  = []string{"https://user.mypikpak.com", "https://user.mypikpak.net"}
)

// 网页版的身份。每个请求都要带一个「验证令牌」，申请令牌时要用这些盐给设备号和时间签名。
const (
	clientID      = "YUMx5nI8ZU8Ap8pm"
	clientVersion = "2.0.0"
	packageName   = "mypikpak.com"
	ua            = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

var salts = []string{
	"C9qPpZLN8ucRTaTiUMWYS9cQvWOE", "+r6CQVxjzJV6LCV", "F", "pFJRC", "9WXYIDGrwTCz2OiVlgZa90qpECPD6olt", "/750aCr4lm/Sly/c",
	"RB+DT/gZCrbV", "", "CyLsf7hdkIRxRm215hl", "7xHvLi2tOYP0Y92b", "ZGTXXxu8E/MIWaEDB+Sm/", "1UI3",
	"E7fP5Pfijd+7K+t6Tg/NhuLq0eEUVChpJSkrKxpO", "ihtqpG6FMt65+Xk+tWUH2", "NhXXU9rg4XXdzo7u5o",
}

func sign(device, timestamp string) string {
	s := clientID + clientVersion + packageName + device + timestamp
	for _, salt := range salts {
		sum := md5.Sum([]byte(s + salt))
		s = hex.EncodeToString(sum[:])
	}
	return "1." + s
}

// apiError 是 PikPak 接口返回的错误。
type apiError struct {
	Kind   string `json:"error"` // 如 captcha_invalid
	Code   int    `json:"error_code"`
	Desc   string `json:"error_description"`
	Status int    `json:"-"` // HTTP 状态码
}

func (e *apiError) Error() string {
	if e.Desc != "" {
		return fmt.Sprintf("PikPak：%s（%s）", e.Desc, e.Kind)
	}
	return "PikPak 返回错误：" + e.Kind
}

type client struct {
	http     *http.Client
	accounts *account.Store
	device   string
	host     atomic.Int32 // 上次连得上的域名（hosts 里第几个）
	skew     atomic.Int64 // 本机时间比服务器慢多少毫秒：签名里带时间，本机时间不准时用服务器的

	mu    sync.Mutex
	token string
	until time.Time

	authMu  sync.Mutex      // 换登录令牌一次只换一个（见 bearer）
	leaving atomic.Bool     // 软件要退出了：不再开始换令牌
	quit    context.Context // 退出时等不及了：正在换的也取消
	giveUp  context.CancelFunc
	plan    plan // 哪些文件要一起转存（见 transfer.go）
}

func newClient(h *http.Client, accounts *account.Store) *client {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	c := &client{http: h, accounts: accounts, device: hex.EncodeToString(b)}
	c.quit, c.giveUp = context.WithCancel(context.Background())
	return c
}

// do 用网页版的身份（不登录）发一次请求。
func (c *client) do(ctx context.Context, method string, hosts []string, path string, body any, token string, out any) error {
	h := http.Header{}
	h.Set("User-Agent", ua)
	h.Set("Referer", "https://mypikpak.com/")
	h.Set("X-Client-ID", clientID)
	h.Set("X-Device-ID", c.device)
	if token != "" {
		h.Set("X-Captcha-Token", token)
	}
	return c.send(ctx, method, hosts, path, h, body, out, true)
}

// notSent：请求肯定还没送到服务器（域名解析、连接就失败了），换个域名再发一次不会重复。
func notSent(err error) bool {
	var op *net.OpError
	var dns *net.DNSError
	return errors.As(err, &dns) || errors.As(err, &op) && (op.Op == "dial" || op.Op == "proxyconnect")
}

// send 发一次请求；一个域名连不上时换另一个。body 是 url.Values 时按表单发，别的按 JSON 发；out 为 nil 表示不看返回的内容。
// again 为 false 的请求（转存、换令牌：重复一次就坏事）只在肯定没送到时才换域名重发。
func (c *client) send(ctx context.Context, method string, hosts []string, path string, header http.Header, body, out any, again bool) error {
	var payload []byte
	kind := "application/json"
	switch b := body.(type) {
	case nil:
	case url.Values:
		payload, kind = []byte(b.Encode()), "application/x-www-form-urlencoded"
	default:
		var err error
		if payload, err = json.Marshal(body); err != nil {
			return err
		}
	}
	first := int(c.host.Load())
	var last error
	for i := range hosts {
		n := (first + i) % len(hosts)
		req, err := http.NewRequestWithContext(ctx, method, hosts[n]+path, bytes.NewReader(payload))
		if err != nil {
			return err
		}
		req.Header = header.Clone()
		req.Header.Set("Content-Type", kind)
		resp, err := c.http.Do(req)
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			last = engine.Friendly(err)
			if !again && !notSent(err) {
				return last
			}
			continue
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, 32<<20))
		resp.Body.Close()
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			last = engine.Friendly(err)
			if !again {
				return last
			}
			continue
		}
		c.host.Store(int32(n))
		if d, err := http.ParseTime(resp.Header.Get("Date")); err == nil {
			c.skew.Store(time.Until(d).Milliseconds())
		}
		var ae apiError
		if json.Unmarshal(data, &ae) == nil && ae.Kind != "" {
			ae.Status = resp.StatusCode
			return &ae
		}
		if resp.StatusCode/100 != 2 {
			return &engine.HTTPError{Code: resp.StatusCode, Status: resp.Status}
		}
		if out == nil {
			return nil
		}
		if err := json.Unmarshal(data, out); err != nil {
			return fmt.Errorf("PikPak 返回了无法识别的数据（HTTP %d）", resp.StatusCode)
		}
		return nil
	}
	return last
}

// captcha 返回验证令牌（几分钟内可以反复用）。old 是刚才用着失效的那个：已经有别的请求换过新的就直接用新的。
func (c *client) captcha(ctx context.Context, old string) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.token != "" && c.token != old && time.Now().Before(c.until) {
		return c.token, nil
	}
	for attempt := 0; ; attempt++ {
		now := time.Now()
		if skew := time.Duration(c.skew.Load()) * time.Millisecond; skew.Abs() > time.Minute {
			now = now.Add(skew)
		}
		ts := strconv.FormatInt(now.UnixMilli(), 10)
		body := map[string]any{
			"client_id": clientID, "action": "GET:/drive/v1/share", "device_id": c.device, "captcha_token": "",
			"meta": map[string]string{"captcha_sign": sign(c.device, ts), "client_version": clientVersion,
				"package_name": packageName, "timestamp": ts, "user_id": ""},
		}
		var r struct {
			Token     string `json:"captcha_token"`
			ExpiresIn int64  `json:"expires_in"`
			URL       string `json:"url"`
		}
		err := c.do(ctx, http.MethodPost, userHosts, "/v1/shield/captcha/init", body, "", &r)
		if err == nil && r.Token != "" {
			c.token, c.until = r.Token, time.Now().Add(time.Duration(max(r.ExpiresIn-30, 30))*time.Second)
			return c.token, nil
		}
		var ae *apiError
		if errors.As(err, &ae) && attempt == 0 { // 本机时间不准时签名会被拒：上面已经记下了服务器的时间，再试一次
			continue
		}
		if err == nil {
			err = errors.New("PikPak 要求人机验证（网络环境被风控了）：换个代理节点，过一会儿再试")
		}
		return "", err
	}
}

// get 带着验证令牌调网盘接口；令牌失效时换一个再试。
func (c *client) get(ctx context.Context, path string, q url.Values, out any) error {
	old := ""
	for attempt := 0; ; attempt++ {
		tok, err := c.captcha(ctx, old)
		if err != nil {
			return err
		}
		err = c.do(ctx, http.MethodGet, driveHosts, path+"?"+q.Encode(), nil, tok, out)
		var ae *apiError
		if errors.As(err, &ae) && strings.Contains(ae.Kind, "captcha") && attempt < 2 {
			old = tok
			continue
		}
		return err
	}
}
