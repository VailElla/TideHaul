package baidu

import (
	"errors"
	"fmt"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"strings"

	"pandl/internal/account"
	"pandl/internal/engine"
)

var (
	reTitle  = regexp.MustCompile(`(?is)<title[^>]*>(.*?)</title>`)
	reScript = regexp.MustCompile(`(?is)<(script|style)[^>]*>.*?</(script|style)>`)
	reTag    = regexp.MustCompile(`(?s)<[^>]*>`)
	reSpace  = regexp.MustCompile(`\s+`)
	reToken  = regexp.MustCompile(`[A-Za-z0-9_\-%]{24,}`) // 长串（token、签名、Cookie 值）打码
)

// notJSON 在百度接口回的不是 JSON（多半是网页）时调用：把是什么写进日志（接口路径、状态码、页面标题和开头的文字，
// 长串打码，不含 Cookie），再按页面内容给出能看懂的错误。以前只说「无法识别的数据（HTTP 200）」，用户和我们都不知道是哪种。
func notJSON(u string, resp *http.Response, data []byte) error {
	path, loc := u, ""
	if pu, err := url.Parse(u); err == nil {
		path = pu.Path
		// 被跳转到了别的页面（例如安全验证、登录页）：记下最后落到哪
		if f := resp.Request; f != nil && f.URL != nil && f.URL.Host+f.URL.Path != pu.Host+pu.Path {
			loc = f.URL.Host + f.URL.Path
		}
	}
	text := string(data)
	title := ""
	if m := reTitle.FindStringSubmatch(text); m != nil {
		title = strings.TrimSpace(reSpace.ReplaceAllString(m[1], " "))
	}
	body := reTag.ReplaceAllString(reScript.ReplaceAllString(text, " "), " ")
	body = strings.TrimSpace(reSpace.ReplaceAllString(body, " "))
	if r := []rune(body); len(r) > 160 {
		body = string(r[:160]) + "…"
	}
	log.Printf("百度接口 %s 回的不是 JSON：HTTP %d，%s，%d 字节，标题「%s」，跳转 %s，内容：%s",
		path, resp.StatusCode, resp.Header.Get("Content-Type"), len(data), reToken.ReplaceAllString(title, "***"),
		loc, reToken.ReplaceAllString(body, "***"))

	all := strings.ToLower(text + " " + loc)
	has := func(words ...string) bool {
		for _, w := range words {
			if strings.Contains(all, strings.ToLower(w)) {
				return true
			}
		}
		return false
	}
	switch {
	case len(strings.TrimSpace(text)) == 0:
		return fmt.Errorf("百度没有返回内容（%s，HTTP %d），请稍后再试", path, resp.StatusCode)
	case has("wappass.baidu.com", "安全验证", "verify.baidu.com", "百度安全验证", "seccaptcha"):
		return engine.Permanent(errors.New("百度要求安全验证（访问太频繁或网络环境异常）：请在浏览器里打开这个分享链接、" +
			"按提示完成验证，过几分钟再重试；一次少下几个文件"))
	case has("访问过于频繁", "请求过于频繁", "操作太频繁", "too many requests"):
		return errors.New("百度说访问太频繁，请过几分钟再试，一次少下几个文件")
	case has("passport.baidu.com/v2/?login", "请登录", "登录百度帐号", "登录百度账号"):
		return engine.Permanent(fmt.Errorf("百度网盘%w", account.ErrExpired))
	case has("百度网盘客户端", "请使用客户端", "客户端下载"):
		return engine.Permanent(errors.New("百度要求用「百度网盘」客户端下载这个文件，网页方式下不了"))
	}
	return fmt.Errorf("百度返回了无法识别的数据（%s，HTTP %d，页面「%s」）", path, resp.StatusCode, title)
}
