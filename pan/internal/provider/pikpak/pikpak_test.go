package pikpak

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"pandl/internal/account"
	"pandl/internal/engine"
	"pandl/internal/share"
)

// provider 返回一个没登录的 PikPak。
func provider(t *testing.T) *Provider {
	t.Helper()
	store, err := account.Open(filepath.Join(t.TempDir(), "accounts"), nil)
	if err != nil {
		t.Fatal(err)
	}
	return New(http.DefaultClient, store)
}

// fake 是假的 PikPak：一个带密码的分享，根目录有一个文件夹和一个视频，文件夹里有 130 个文件（要翻页）和一个压缩包。
type fake struct {
	srv        *httptest.Server
	mux        *http.ServeMux
	tokens     map[string]bool // 有效的验证令牌
	inits      int
	opens      int
	details    int
	passTokens map[string]bool
	blob       []byte
	hash       string
	expireOnce bool                                          // 下一次接口请求时让验证令牌失效一次
	badSign    bool                                          // 第一次申请令牌时说签名不对（模拟本机时间不准）
	bearer     func(http.ResponseWriter, *http.Request) bool // 看登录的令牌对不对（transfer_test.go）
}

const pass = "1234"

func say(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func (f *fake) file(id string) map[string]any {
	m := map[string]any{"kind": "drive#file", "id": id, "name": id + ".mkv", "size": fmt.Sprint(len(f.blob)), "hash": f.hash,
		"user_modified_time": "2026-12-12T08:28:28.320+08:00", "web_content_link": "", "medias": []any{},
		"audit": map[string]any{"status": "STATUS_OK", "message": "Normal resource"}}
	if id == "zip" {
		m["name"] = "资料.zip"
	}
	if strings.HasPrefix(id, "cut") && id != "cut" { // 内容都一样，不写 hash：免得找存好的那一份时靠内容就对上了
		m["hash"] = ""
	}
	return m
}

func newFake(t *testing.T) *fake {
	f := &fake{tokens: map[string]bool{}, passTokens: map[string]bool{}, blob: make([]byte, 700_000)}
	_, _ = rand.Read(f.blob)
	f.hash, _ = gcid(context.Background(), bytes.NewReader(f.blob), int64(len(f.blob)))
	mux := http.NewServeMux()
	f.mux = mux
	mux.HandleFunc("/v1/shield/captcha/init", func(w http.ResponseWriter, r *http.Request) {
		f.inits++
		var b struct {
			Device string            `json:"device_id"`
			Meta   map[string]string `json:"meta"`
		}
		_ = json.NewDecoder(r.Body).Decode(&b)
		if b.Meta["captcha_sign"] != sign(b.Device, b.Meta["timestamp"]) || b.Device != r.Header.Get("X-Device-ID") || f.badSign {
			f.badSign = false
			say(w, 400, map[string]any{"error": "invalid captcha_sign", "error_code": 9, "error_description": "sign error"})
			return
		}
		tok := fmt.Sprintf("tok%d", f.inits)
		f.tokens[tok] = true
		say(w, 200, map[string]any{"captcha_token": tok, "expires_in": 300})
	})
	check := func(w http.ResponseWriter, r *http.Request) bool {
		if f.bearer != nil && r.Header.Get("Authorization") != "" { // 登录以后不用验证令牌
			return f.bearer(w, r)
		}
		tok := r.Header.Get("X-Captcha-Token")
		if f.expireOnce {
			f.expireOnce = false
			delete(f.tokens, tok)
		}
		if !f.tokens[tok] {
			say(w, 400, map[string]any{"error": "captcha_invalid", "error_code": 9, "error_description": "Verification code is invalid"})
			return false
		}
		return true
	}
	mux.HandleFunc("/drive/v1/share", func(w http.ResponseWriter, r *http.Request) {
		if !check(w, r) {
			return
		}
		f.opens++
		q := r.URL.Query()
		switch {
		case q.Get("share_id") != "VPshare":
			say(w, 200, map[string]any{"share_status": "NOT_FOUND", "share_status_text": "Share Not Found", "files": []any{}})
		case q.Get("pass_code") == "":
			say(w, 200, map[string]any{"share_status": "PASS_CODE_EMPTY", "files": []any{}})
		case q.Get("pass_code") != pass:
			say(w, 200, map[string]any{"share_status": "PASS_CODE_ERROR", "files": []any{}})
		default:
			tok := fmt.Sprintf("pass%d", f.opens)
			f.passTokens[tok] = true
			say(w, 200, map[string]any{"share_status": "OK", "title": "我的分享", "pass_code_token": tok})
		}
	})
	mux.HandleFunc("/drive/v1/share/detail", func(w http.ResponseWriter, r *http.Request) {
		if !check(w, r) {
			return
		}
		f.details++
		q := r.URL.Query()
		if !f.passTokens[q.Get("pass_code_token")] {
			say(w, 200, map[string]any{"share_status": "PASS_CODE_ERROR"})
			return
		}
		switch q.Get("parent_id") {
		case "":
			say(w, 200, map[string]any{"share_status": "OK", "next_page_token": "", "files": []any{
				map[string]any{"kind": "drive#folder", "id": "dir", "name": "第一季", "size": "0"}, f.file("v0")}})
		case "dir":
			from, files := 0, []any{}
			_, _ = fmt.Sscanf(q.Get("page_token"), "p%d", &from)
			for i := from; i < min(from+100, 130); i++ {
				files = append(files, f.file(fmt.Sprintf("ep%03d", i)))
			}
			next := ""
			if from+100 < 130 {
				next = fmt.Sprintf("p%d", from+100)
			} else {
				files = append(files, f.file("zip"))
			}
			say(w, 200, map[string]any{"share_status": "OK", "next_page_token": next, "files": files})
		default:
			say(w, 400, map[string]any{"error": "share_only_allow_get_detail_for_folder", "error_code": 9, "error_description": "This is not a folder"})
		}
	})
	mux.HandleFunc("/drive/v1/share/file_info", func(w http.ResponseWriter, r *http.Request) {
		if !check(w, r) {
			return
		}
		q := r.URL.Query()
		if !f.passTokens[q.Get("pass_code_token")] {
			say(w, 200, map[string]any{"share_status": "PASS_CODE_ERROR"})
			return
		}
		m := f.file(q.Get("file_id"))
		if q.Get("file_id") != "zip" {
			m["medias"] = []any{
				map[string]any{"is_origin": false, "media_name": "720P", "link": map[string]any{"url": f.srv.URL + "/low"}},
				map[string]any{"is_origin": true, "media_name": "Original", "link": map[string]any{"url": f.srv.URL + "/origin"}},
			}
		}
		switch id := q.Get("file_id"); {
		case strings.HasPrefix(id, "cut"): // 只给前面 40%
			m["params"] = map[string]any{"anonymous_play_range": "0.40", "anonymous_play_seconds": "120"}
			m["medias"].([]any)[1].(map[string]any)["link"] = map[string]any{"url": f.srv.URL + "/cut"}
		case id == "busy": // 问给多少时正好被限流：不能当成不给
			m["params"] = map[string]any{"anonymous_play_range": "0.40", "anonymous_play_seconds": "120"}
			m["medias"].([]any)[1].(map[string]any)["link"] = map[string]any{"url": f.srv.URL + "/busy"}
		case id == "said": // 说只给 40%，其实全都给
			m["params"] = map[string]any{"anonymous_play_range": "0.40", "anonymous_play_seconds": "120"}
		case id == "short":
			m["params"] = map[string]any{"anonymous_play_range": "1.00", "anonymous_play_seconds": "120"}
		}
		say(w, 200, map[string]any{"share_status": "OK", "file_info": m})
	})
	mux.HandleFunc("/busy", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusTooManyRequests) })
	mux.HandleFunc("/origin", func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "", time.Time{}, bytes.NewReader(f.blob))
	})
	mux.HandleFunc("/cut", func(w http.ResponseWriter, r *http.Request) { // 和真的一样：给前 40% 和最后 2%，中间是 416
		var from int
		size := len(f.blob)
		_, _ = fmt.Sscanf(r.Header.Get("Range"), "bytes=%d-", &from)
		to := size - 1
		if from < size*4/10 {
			to = size*4/10 - 1
		} else if from < size*98/100 {
			w.Header().Set("Content-Range", fmt.Sprintf("bytes */%d", size))
			w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
			return
		}
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", from, to, size))
		w.WriteHeader(http.StatusPartialContent)
		_, _ = w.Write(f.blob[from : to+1])
	})
	f.srv = httptest.NewServer(mux)
	t.Cleanup(f.srv.Close)
	oldD, oldU := driveHosts, userHosts
	driveHosts, userHosts = []string{f.srv.URL}, []string{f.srv.URL}
	t.Cleanup(func() { driveHosts, userHosts = oldD, oldU })
	return f
}

func link(extra ...string) share.Link {
	l := share.Link{Provider: share.PikPak, ID: "VPshare"}
	if len(extra) > 0 {
		l.Extra = map[string]string{"sub": extra[0]}
	}
	return l
}

func TestPassword(t *testing.T) {
	newFake(t)
	p := provider(t)
	ctx := context.Background()
	for _, c := range []struct {
		pwd   string
		wrong bool
	}{{"", false}, {"9999", true}} {
		_, err := p.Open(ctx, link(), c.pwd)
		var pe *share.PasswordError
		if !errors.As(err, &pe) || pe.Wrong != c.wrong || pe.Label != "密码" {
			t.Fatalf("密码 %q：%v", c.pwd, err)
		}
	}
	if _, err := p.Open(ctx, share.Link{ID: "other"}, pass); !errors.Is(err, share.ErrNotFound) {
		t.Fatalf("分享不存在：%v", err)
	}
}

func TestListAndDownload(t *testing.T) {
	f := newFake(t)
	ctx := context.Background()
	s, err := provider(t).Open(ctx, link(), pass)
	if err != nil {
		t.Fatal(err)
	}
	root, err := s.List(ctx, "")
	if err != nil || len(root) != 2 || !root[0].IsDir || root[0].Size != -1 || root[1].Size != int64(len(f.blob)) || root[1].ModTime == 0 {
		t.Fatalf("根目录：%v %+v", err, root)
	}
	if s.Title() != "我的分享" {
		t.Fatalf("标题：%s", s.Title())
	}
	sub, err := s.List(ctx, "dir")
	if err != nil || len(sub) != 131 || sub[129].Path != "第一季/ep129.mkv" {
		t.Fatalf("子文件夹：%v 共 %d 个", err, len(sub))
	}
	r := provider(t).Resolver()
	raw, err := s.TaskSource(sub[5])
	if err != nil {
		t.Fatal(err)
	}
	opens := f.opens
	src, err := r.Resolve(ctx, raw, false)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasSuffix(src.URL, "/origin") || src.Size != int64(len(f.blob)) || src.FileName != "ep005.mkv" || src.VerifyName != "GCID" ||
		src.MaxConns != 8 {
		t.Fatalf("来源不对：%+v", src)
	}
	// 同一个分享的下一个文件不用重新打开分享
	raw2, _ := s.TaskSource(root[1])
	if _, err := r.Resolve(ctx, raw2, false); err != nil || f.opens != opens+1 {
		t.Fatalf("第二个文件：%v，打开分享 %d 次", err, f.opens-opens)
	}
	// 校验：对的通过，坏的不通过
	dir := t.TempDir()
	good, bad := filepath.Join(dir, "good"), filepath.Join(dir, "bad")
	_ = os.WriteFile(good, f.blob, 0o644)
	broken := append([]byte{}, f.blob...)
	broken[300_000] ^= 1
	_ = os.WriteFile(bad, broken, 0o644)
	if err := src.Verify(ctx, good); err != nil {
		t.Fatalf("好文件没通过校验：%v", err)
	}
	if err := src.Verify(ctx, bad); err == nil {
		t.Fatal("坏文件通过了校验")
	}
}

// 大的压缩包这些：没登录拿不到地址，要说清楚，也不要自动重试
func TestNeedLogin(t *testing.T) {
	newFake(t)
	ctx := context.Background()
	s, err := provider(t).Open(ctx, link(), pass)
	if err != nil {
		t.Fatal(err)
	}
	sub, err := s.List(ctx, "dir")
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := s.TaskSource(sub[len(sub)-1])
	_, err = provider(t).Resolver().Resolve(ctx, raw, false)
	if !engine.IsPermanent(err) || !strings.Contains(err.Error(), "登录") {
		t.Fatalf("压缩包：%v", err)
	}
}

// 长视频 PikPak 只让没登录的人看前面一部分：开始下之前就说清楚，也不要自动重试
func TestAnonymousPart(t *testing.T) {
	f := newFake(t)
	r := provider(t).Resolver()
	for id, whole := range map[string]bool{"cut": false, "busy": true, "said": true, "short": true} {
		raw, _ := json.Marshal(taskSource{Share: "VPshare", Pwd: pass, File: id, Name: id + ".mkv", Size: int64(len(f.blob))})
		src, err := r.Resolve(context.Background(), raw, false)
		if whole {
			if err != nil || src.Size != int64(len(f.blob)) {
				t.Fatalf("%s：%v", id, err)
			}
		} else if !engine.IsPermanent(err) || !strings.Contains(err.Error(), "前 40%") {
			t.Fatalf("%s：%v", id, err)
		}
	}
}

// 链接后半段指向分享里的文件夹 / 文件
func TestSubLink(t *testing.T) {
	newFake(t)
	ctx := context.Background()
	for sub, want := range map[string]int{"dir": 131, "v0": 2} {
		s, err := provider(t).Open(ctx, link(sub), pass)
		if err != nil {
			t.Fatal(err)
		}
		if l, err := s.List(ctx, ""); err != nil || len(l) != want {
			t.Fatalf("%s：%v，%d 个", sub, err, len(l))
		}
	}
}

// 令牌失效换新的、密码令牌过期重新打开分享、第一次签名被拒再试一次
func TestTokensRenewed(t *testing.T) {
	f := newFake(t)
	ctx := context.Background()
	f.badSign = true
	s, err := provider(t).Open(ctx, link(), pass)
	if err != nil {
		t.Fatal("第一次签名被拒后没有再试：", err)
	}
	root, err := s.List(ctx, "")
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := s.TaskSource(root[1])
	r := provider(t).Resolver()
	if _, err := r.Resolve(ctx, raw, false); err != nil {
		t.Fatal(err)
	}
	f.expireOnce = true
	if _, err := r.Resolve(ctx, raw, false); err != nil {
		t.Fatal("验证令牌失效后没有换新的：", err)
	}
	f.passTokens = map[string]bool{}
	if _, err := r.Resolve(ctx, raw, false); err != nil {
		t.Fatal("密码令牌过期后没有重新打开分享：", err)
	}
}

// 一个域名连不上时换备用域名；都连不上时不能把 Go 的原文给用户看（国外网盘要开代理的提示在 engine 的测试里）
func TestHosts(t *testing.T) {
	f := newFake(t)
	dead := httptest.NewServer(http.NotFoundHandler())
	dead.Close()
	ctx := context.Background()
	driveHosts, userHosts = []string{dead.URL, f.srv.URL}, []string{dead.URL, f.srv.URL}
	if _, err := provider(t).Open(ctx, link(), pass); err != nil {
		t.Fatal("没有换备用域名：", err)
	}
	driveHosts, userHosts = []string{dead.URL}, []string{dead.URL}
	if _, err := provider(t).Open(ctx, link(), pass); err == nil || strings.Contains(err.Error(), "dial") {
		t.Fatal("连不上时的提示：", err)
	}
}

func TestNum(t *testing.T) {
	for s, want := range map[string]int64{`"12893054"`: 12893054, `5`: 5, `""`: 0, `null`: 0} {
		var n num
		if err := json.Unmarshal([]byte(s), &n); err != nil || int64(n) != want {
			t.Errorf("%s → %d %v", s, n, err)
		}
	}
}
