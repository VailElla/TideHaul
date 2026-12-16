package account

import (
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestStoreRoundTripEncrypted(t *testing.T) {
	path := filepath.Join(t.TempDir(), "accounts.dat")
	s, err := Open(path, nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := s.Put(Account{Provider: "pan123", UID: "42", Nickname: "测试", Token: "secret-token-xyz"}); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(path)
	if strings.Contains(string(raw), "secret-token-xyz") || strings.Contains(string(raw), "测试") {
		t.Fatal("账号文件里不应该能直接看到令牌")
	}
	s2, err := Open(path, nil)
	if err != nil {
		t.Fatal(err)
	}
	a, ok := s2.Get("pan123")
	if !ok || a.Token != "secret-token-xyz" || a.Nickname != "测试" || a.UpdatedAt == 0 {
		t.Fatalf("读回的账号不对：%+v", a)
	}
	if err := s2.Delete("pan123"); err != nil {
		t.Fatal(err)
	}
	s3, _ := Open(path, nil)
	if _, ok := s3.Get("pan123"); ok {
		t.Fatal("退出登录后账号应该被删除")
	}
}

func TestCorruptFileIgnored(t *testing.T) {
	path := filepath.Join(t.TempDir(), "accounts.dat")
	os.WriteFile(path, []byte(fileMagic+"!!!"), 0o600)
	s, err := Open(path, nil)
	if err == nil || s == nil || len(s.List()) != 0 {
		t.Fatalf("损坏的文件应返回空账号和提示：%v", err)
	}
}

func TestJWTExpiry(t *testing.T) {
	payload := base64.RawURLEncoding.EncodeToString([]byte(`{"exp":1893456000,"id":1}`))
	if got := JWTExpiry("aaa." + payload + ".sig"); got != 1893456000 {
		t.Fatalf("got %d", got)
	}
	if JWTExpiry("not-a-jwt") != 0 {
		t.Fatal("非 JWT 应返回 0")
	}
}

// 登录失效的标记：只对被拒的那一次登录有效；检查的时候用户退出、重新登录了，不能把旧的存回去
func TestExpiredMark(t *testing.T) {
	path := filepath.Join(t.TempDir(), "acc.dat")
	s, err := Open(path, nil)
	if err != nil {
		t.Fatal(err)
	}
	old := Account{Provider: "x", Nickname: "旧", Token: "1", Cookies: map[string]string{"a": "1"}}
	s.SetExpired(old)
	if s.Expired("x") {
		t.Fatal("没有登录，谈不上失效")
	}
	_ = s.Put(old)
	s.SetExpired(old)
	if !s.Expired("x") {
		t.Fatal("应该记下失效了")
	}
	if a, ok := s.Get("x"); !ok || a.Nickname != "旧" {
		t.Fatal("失效了账号也要留着，界面上要说是哪个账号")
	}
	if again, err := Open(path, nil); err != nil || again.Expired("x") {
		t.Fatal("失效不存盘：下次启动重新问")
	}
	fresh := old
	fresh.Token = "2"
	_ = s.Put(fresh)
	if s.Expired("x") {
		t.Fatal("重新登录以后就不是失效的了")
	}
	s.SetExpired(old)
	if s.Expired("x") {
		t.Fatal("被拒的是以前那次登录，不能算到新的头上")
	}

	// 查的时候用户重新登录了：旧账号查到的结果不要
	got := old
	got.Nickname = "旧的新名字"
	if err := s.Refresh(old, got); err != nil {
		t.Fatal(err)
	}
	if a, _ := s.Get("x"); a.Token != "2" || a.Nickname != "旧" {
		t.Fatalf("新登录被旧的盖掉了：%+v", a)
	}
	// 凭证没变：更新名字，并且去掉失效标记
	s.SetExpired(fresh)
	got = fresh
	got.Nickname = "新名字"
	_ = s.Refresh(fresh, got)
	if a, _ := s.Get("x"); a.Nickname != "新名字" || s.Expired("x") {
		t.Fatalf("应该更新：%+v", a)
	}
	// 查的过程里换了令牌（PikPak）：got 里已经是新的那份
	rotated := got
	rotated.Token = "3"
	_ = s.Put(rotated)
	rotated.Nickname = "换过令牌"
	_ = s.Refresh(got, rotated)
	if a, _ := s.Get("x"); a.Token != "3" || a.Nickname != "换过令牌" {
		t.Fatalf("换过令牌的也要更新：%+v", a)
	}
	// 查的时候退出了登录：不能又冒出来
	_ = s.Delete("x")
	_ = s.Refresh(rotated, rotated)
	if _, ok := s.Get("x"); ok {
		t.Fatal("退出了的登录又被存回去了")
	}
}

func TestNeedsLogin(t *testing.T) {
	for _, c := range []struct {
		err  error
		want bool
	}{
		{fmt.Errorf("123云盘%w", ErrExpired), true},
		{fmt.Errorf("外面再包一层：%w", NeedLogin(errors.New("要登录"))), true},
		{errors.New("要登录"), false},
		{nil, false},
	} {
		if got := NeedsLogin(c.err); got != c.want {
			t.Errorf("%v：%v", c.err, got)
		}
	}
	if s := NeedLogin(errors.New("要登录")).Error(); s != "要登录" {
		t.Errorf("显示的文字不能变：%s", s)
	}
}
