package telegram

import (
	"strings"
	"testing"
)

func TestMixedPaste(t *testing.T) {
	text := "tg://saved https://telegram.dog/example/21 t.me/example/21 https://t.me/share/url https://example.test/video magnet:?xt=urn:btih:123"
	links := FindLinks(text)
	if len(links) != 2 || !links[0].Saved || links[1].Post != 21 {
		t.Fatal("mixed links not deduplicated by peer/post")
	}
	rest := WithoutLinks(text)
	if strings.Contains(rest, "tg://") || strings.Contains(rest, "example/21") || !strings.Contains(rest, "https://t.me/share/url https://example.test/video magnet:?xt=urn:btih:123") {
		t.Fatal("did not preserve non-telegram input")
	}
}
