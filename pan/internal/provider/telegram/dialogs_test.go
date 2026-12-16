package telegram

import (
	"context"
	"fmt"
	"path/filepath"
	"strings"
	"testing"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/tg"
)

// plain 是不加密的假保护器（测试用）。
type plain struct{}

func (plain) Protect(b []byte) ([]byte, error)   { return b, nil }
func (plain) Unprotect(b []byte) ([]byte, error) { return b, nil }

// fakeTG 是假的 Telegram 服务器：按请求的类型回一个准备好的结果，并记下收到过哪些请求。
type fakeTG struct {
	answer func(in bin.Encoder) (bin.Encoder, error)
	calls  []string
}

func (f *fakeTG) Invoke(_ context.Context, in bin.Encoder, out bin.Decoder) error {
	f.calls = append(f.calls, strings.TrimSuffix(strings.TrimPrefix(fmt.Sprintf("%T", in), "*tg."), "Request"))
	r, err := f.answer(in)
	if err != nil {
		return err
	}
	var b bin.Buffer
	if err := r.Encode(&b); err != nil {
		return err
	}
	return out.Decode(&b)
}

func (f *fakeTG) count(name string) (n int) {
	for _, c := range f.calls {
		if c == name {
			n++
		}
	}
	return n
}

func testManager(t *testing.T) *Manager {
	t.Helper()
	st, err := openStore(filepath.Join(t.TempDir(), "telegram.dat"), plain{})
	if err != nil {
		t.Fatal(err)
	}
	if err := st.setUser(&User{ID: 1, Name: "我"}); err != nil {
		t.Fatal(err)
	}
	return &Manager{store: st, sessions: map[string]*chanSession{}}
}

var (
	fakeSelf   = &tg.User{ID: 1, AccessHash: 11, Self: true, FirstName: "我"}
	fakeFriend = &tg.User{ID: 2, AccessHash: 22, FirstName: "小明", Username: "xiaoming"}
	fakeBot    = &tg.User{ID: 777, AccessHash: 33, Bot: true, BotInfoVersion: 1, FirstName: "文件机器人", Username: "file_bot"}
	// 频道的 ID 和机器人的一样（两套编号，会撞上）
	fakeChannel = &tg.Channel{ID: 777, AccessHash: 44, Title: "某频道", Broadcast: true, Photo: &tg.ChatPhotoEmpty{}}
)

func fakeDialogs() *tg.MessagesDialogs {
	d := &tg.MessagesDialogs{
		Chats: []tg.ChatClass{fakeChannel},
		Users: []tg.UserClass{fakeSelf, fakeFriend, fakeBot},
	}
	for i, p := range []tg.PeerClass{&tg.PeerUser{UserID: 2}, &tg.PeerUser{UserID: 777}, &tg.PeerChannel{ChannelID: 777}, &tg.PeerUser{UserID: 1}} {
		d.Dialogs = append(d.Dialogs, &tg.Dialog{Peer: p, TopMessage: 10 + i})
		d.Messages = append(d.Messages, &tg.Message{ID: 10 + i, PeerID: p, Date: 1000 + i})
	}
	return d
}

func TestDialogsListBotsAndSaved(t *testing.T) {
	m := testManager(t)
	srv := &fakeTG{answer: func(in bin.Encoder) (bin.Encoder, error) { return fakeDialogs(), nil }}
	ds, err := m.dialogs(context.Background(), tg.NewClient(srv))
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, d := range ds {
		got = append(got, fmt.Sprintf("%s|%s|%s|%d", d.Kind, d.Title, d.URL, d.Date))
	}
	want := []string{
		"saved|收藏夹|tg://saved|1003", // 收藏夹在最前面
		"bot|文件机器人|https://t.me/file_bot|1001",
		"channel|某频道|https://t.me/c/777|1002",
	}
	if strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Fatalf("对话列表：\n%s\n应该是：\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
	// 机器人和频道的 ID 一样，缓存不能互相盖掉
	if p, _ := m.store.peer(peerIDKey(777)); p.Kind != kindChannel || p.Hash != 44 {
		t.Fatalf("缓存的频道 = %+v", p)
	}
	if p, _ := m.store.peer(peerNameKey("file_bot")); p.Kind != kindBot || p.Hash != 33 {
		t.Fatalf("缓存的机器人 = %+v", p)
	}
}

func TestResolveBotAndUser(t *testing.T) {
	m := testManager(t)
	srv := &fakeTG{answer: func(in bin.Encoder) (bin.Encoder, error) {
		switch r := in.(type) {
		case *tg.ContactsResolveUsernameRequest:
			u := fakeBot
			if r.Username == "xiaoming" {
				u = fakeFriend
			}
			return &tg.ContactsResolvedPeer{Peer: &tg.PeerUser{UserID: u.ID}, Users: []tg.UserClass{u}}, nil
		case *tg.UsersGetUsersRequest:
			return &tg.UserClassVector{Elems: []tg.UserClass{fakeBot}}, nil
		}
		return nil, fmt.Errorf("没想到的请求 %T", in)
	}}
	api := tg.NewClient(srv)
	for i := 0; i < 2; i++ {
		r, err := m.resolve(context.Background(), api, Link{Username: "file_bot"})
		if err != nil || r.Kind != kindBot || r.user == nil || r.url() != "https://t.me/file_bot" {
			t.Fatalf("第 %d 次：%+v, %v", i+1, r, err)
		}
	}
	// 第二次用缓存的 ID 查，不再查用户名（Telegram 对查用户名限制得很严）
	if n := srv.count("ContactsResolveUsername"); n != 1 {
		t.Fatalf("查了 %d 次用户名：%v", n, srv.calls)
	}
	if _, err := m.resolve(context.Background(), api, Link{Username: "xiaoming"}); err == nil || !strings.Contains(err.Error(), "收藏夹") {
		t.Fatalf("朋友的用户名应该提示转发到收藏夹，得到 %v", err)
	}
	r, err := m.resolve(context.Background(), api, Link{Saved: true})
	if err != nil || r.Kind != kindSaved || r.ID != 1 || r.url() != SavedURL {
		t.Fatalf("收藏夹：%+v, %v", r, err)
	}
	if _, ok := inputPeer(r.Peer).(*tg.InputPeerSelf); !ok {
		t.Fatal("收藏夹应该用 InputPeerSelf")
	}
}

// 私聊和收藏夹里的消息要用 messages.getMessages 读：它们的消息号是整个账号共用的，不属于某个频道
func TestPrivateMessagesRequest(t *testing.T) {
	m := testManager(t)
	srv := &fakeTG{answer: func(in bin.Encoder) (bin.Encoder, error) {
		return &tg.MessagesMessages{Messages: []tg.MessageClass{&tg.Message{ID: 5, PeerID: &tg.PeerUser{UserID: 777}}}}, nil
	}}
	for _, p := range []Peer{{Kind: kindBot, ID: 777, Hash: 33}, {Kind: kindSaved, ID: 1}} {
		if msgs, err := m.getMessages(context.Background(), tg.NewClient(srv), p, []int{5}); err != nil || len(msgs) != 1 {
			t.Fatalf("%s：%v, %v", p.Kind, msgs, err)
		}
	}
	if srv.count("MessagesGetMessages") != 2 || len(srv.calls) != 2 {
		t.Fatalf("请求：%v", srv.calls)
	}
}

func TestOpenNote(t *testing.T) {
	bot, saved, ch := Peer{Kind: kindBot}, Peer{Kind: kindSaved}, Peer{Kind: kindChannel}
	some := map[string]int{KindFile: 1}
	for _, c := range []struct {
		p      Peer
		l      Link
		counts map[string]int
		want   string
	}{
		{bot, Link{Start: "abc"}, some, "取件链接"},
		{bot, Link{}, nil, "还没有给你发过文件"},
		{bot, Link{}, some, ""},
		{saved, Link{Saved: true}, nil, "转发到收藏夹"},
		{saved, Link{Saved: true}, some, ""},
		{ch, Link{}, nil, ""},
	} {
		got := openNote(c.p, c.l, c.counts)
		if (c.want == "") != (got == "") || !strings.Contains(got, c.want) {
			t.Errorf("%s %+v %v → %q，应该有 %q", c.p.Kind, c.l, c.counts, got, c.want)
		}
	}
}
