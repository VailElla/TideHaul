package quark

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"
	"time"

	"pandl/internal/account"
	"pandl/internal/share"
)

// 要提取码的分享：没填、填错时夸克回的 status 也是 404（和「分享不存在」一样），要看 code 才分得开。
// 下面的 status、code、message 照真实夸克的回答写。
func TestOpenNeedsPasscode(t *testing.T) {
	js := func(w http.ResponseWriter, code int, v any) {
		w.WriteHeader(code)
		json.NewEncoder(w).Encode(v)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/1/clouddrive/share/sharepage/token", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			PwdID    string `json:"pwd_id"`
			Passcode string `json:"passcode"`
		}
		if err := json.NewDecoder(r.Body).Decode(&q); err != nil {
			t.Error(err)
		}
		switch {
		case q.PwdID == "gone":
			js(w, 404, map[string]any{"status": 404, "code": 41006, "message": "分享不存在"})
		case q.PwdID == "strange": // 没见过的错误码，只有 404
			js(w, 404, map[string]any{"status": 404, "code": 41999, "message": "文件已被分享者删除"})
		case q.PwdID == "reworded": // 换了错误码，但话里提到提取码
			js(w, 200, map[string]any{"status": 404, "code": 41998, "message": "请输入提取码"})
		case q.Passcode == "":
			js(w, 200, map[string]any{"status": 404, "code": 41008, "message": "需要提取码"})
		case q.Passcode != "7abc":
			js(w, 200, map[string]any{"status": 404, "code": 41007, "message": "提取码错误"})
		default:
			js(w, 200, map[string]any{"status": 200, "code": 0, "data": map[string]any{"stoken": "ST", "title": "示例歌曲.mp3"}})
		}
	})
	srv := httptest.NewServer(mux)
	old := apiBase
	apiBase = srv.URL + "/1/clouddrive"
	t.Cleanup(func() { apiBase = old; srv.Close() })
	store, err := account.Open(filepath.Join(t.TempDir(), "a.dat"), nil)
	if err != nil {
		t.Fatal(err)
	}
	p := New(&http.Client{Timeout: 10 * time.Second}, store)

	for _, c := range []struct {
		id, pwd  string
		password bool // 应该让用户填提取码
		wrong    bool // 并且说明填错了
		gone     bool // 应该说分享不存在
	}{
		{id: "locked", password: true},
		{id: "locked", pwd: "0000", password: true, wrong: true},
		{id: "locked", pwd: " 7abc "},
		{id: "reworded", password: true},
		{id: "gone", gone: true},
		{id: "gone", pwd: "7abc", gone: true},
		{id: "strange", gone: true},
	} {
		sess, err := p.Open(context.Background(), share.Link{Provider: share.Quark, ID: c.id}, c.pwd)
		var pe *share.PasswordError
		if got := errors.As(err, &pe); got != c.password || got && pe.Wrong != c.wrong {
			t.Fatalf("%+v：%v", c, err)
		}
		if got := errors.Is(err, share.ErrNotFound); got != c.gone {
			t.Fatalf("%+v：%v", c, err)
		}
		if !c.password && !c.gone && (err != nil || sess.Title() != "示例歌曲.mp3") {
			t.Fatalf("%+v：%v", c, err)
		}
	}
}
