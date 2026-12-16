package share

import (
	"crypto/sha1"
	"encoding/base32"
	"encoding/hex"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// DetectResult 是从一段文字里识别出的链接。
type DetectResult struct {
	Shares  []Link   `json:"shares"`  // 网盘分享链接
	Direct  []string `json:"direct"`  // 普通下载链接
	Unknown []string `json:"unknown"` // 网盘网站的链接，但不是能识别的分享链接
}

// 候选链接：带 http(s) 的任意链接，或省略了 https:// 的常见网盘链接。
// 遇到空白、引号和中文标点就结束（中文字符本身不结束，因为直链里可能有中文文件名）。
var candRe = regexp.MustCompile(`(?i)(?:https?://|\b(?:pan\.baidu\.com|yun\.baidu\.com|pan\.quark\.cn|mega\.nz|mega\.co\.nz|mypikpak\.(?:com|net))/)[^\s"'<>，。；！？、（）【】《》「」]+`)

// 提取码：如 “提取码: abcd”“密码：1234”“提取码【abcd】”“提取码是 abcd”“?pwd=xxxx” 以外写在文字里的形式。
var codeRe = regexp.MustCompile(`(?i)(提取码|提取碼|访问码|訪問碼|密码|密碼|passcode|pwd|code)\s*(?:为|為|是)?\s*[:：=]?\s*[【\[（(「『“"]?\s*([A-Za-z0-9]{4,8})\b`)

var (
	// 「无密码」「免提取码」是说没有。要紧挨着：「解压密码：无 提取码：x9y8」「有效期：无⏎提取码：x9y8」后面的照样是
	noneRe = regexp.MustCompile(`(?i)(?:无需?|無需?|免|没有?|沒有?|不需要?|不用|\bno *)$`)
	// 「解压密码」「zip 密码」是压缩包的。只看同一行里挨着的；「某某.zip 密码：x9y8」是文件名，后面的照样是
	zipRe = regexp.MustCompile(`(?i)(?:(?:解压|解壓|压缩|壓縮)(?:\pL{0,4}| +)|(?:^|[^.])(?:zip|rar|7z) *)$`)
	// 「提取码/解压密码：x9y8」「提取码、解压密码：x9y8」：两个是同一个
	bothRe = regexp.MustCompile(`(?:提取码|提取碼|访问码|訪問碼) *[/／、和与&+] *(?:解压|解壓|压缩|壓縮)\pL{0,4}$`)
)

// findCodes 找出一段文字里的提取码，按先后排。写明是「提取码」「访问码」的优先，旁边另外写着的「密码」多半是压缩包的；
// 写明了的也不用看前面是不是在说压缩包（「资源是压缩包 提取码：x9y8」）。
func findCodes(s string) []string {
	var sure, maybe []string
	for _, m := range codeRe.FindAllStringSubmatchIndex(s, -1) {
		before := s[:m[0]]
		if noneRe.MatchString(before) {
			continue
		}
		switch word, code := s[m[2]:m[3]], s[m[4]:m[5]]; word {
		case "提取码", "提取碼", "访问码", "訪問碼":
			sure = append(sure, code)
		default:
			if bothRe.MatchString(before) {
				sure = append(sure, code)
			} else if !zipRe.MatchString(before) {
				maybe = append(maybe, code)
			}
		}
	}
	if len(sure) > 0 {
		return sure
	}
	return maybe
}

// Mega 密钥单独写在文字里时：“密钥: xxxx”。
var megaKeyRe = regexp.MustCompile(`(?i)(?:密钥|解密密钥|key)\s*[:：=]?\s*#?([A-Za-z0-9_-]{22,43})\b`)

var (
	baiduRe     = regexp.MustCompile(`(?i)^https?://(?:pan|yun)\.baidu\.com/(?:p/)?s/(1[A-Za-z0-9_-]+)`) // /p/s/：分享二维码、新版 App 分享出来的格式
	baiduInitRe = regexp.MustCompile(`(?i)^https?://(?:pan|yun)\.baidu\.com/(?:share|wap)/init\?(?:[^#]*&)?surl=([A-Za-z0-9_-]+)`)
	quarkRe     = regexp.MustCompile(`(?i)^https?://pan\.quark\.cn/s/([A-Za-z0-9]+)`)
	pan123Re    = regexp.MustCompile(`(?i)^https?://(?:www\.)?(?:123pan\.com|123pan\.cn|123684\.com|123865\.com|123912\.com|123592\.com)/s/([A-Za-z0-9_-]+)`)
	pan123NewRe = regexp.MustCompile(`(?i)^https?://\d+\.share\.123pan\.cn/123pan/([A-Za-z0-9_-]+)`)
	megaRe      = regexp.MustCompile(`(?i)^https?://mega\.(?:nz|co\.nz|io)/(file|folder)/([A-Za-z0-9_-]{8})(?:#([A-Za-z0-9_-]+))?(?:/(file|folder)/([A-Za-z0-9_-]{8}))?`)
	megaOldRe   = regexp.MustCompile(`(?i)^https?://mega\.(?:nz|co\.nz)/#(F?)!([A-Za-z0-9_-]{8})(?:!([A-Za-z0-9_-]+))?(?:!([A-Za-z0-9_-]{8}))?`)
	// PikPak：/s/分享ID，后面还可以跟「文件夹 ID」（在分享里点进某个文件夹时的网址）
	pikpakRe = regexp.MustCompile(`(?i)^https?://(?:www\.)?mypikpak\.(?:com|net)/s/([A-Za-z0-9_-]+)(?:/([A-Za-z0-9_-]+))?`)
	// BT：磁力链接（btih 是 40 位十六进制或 32 位 base32）、.torrent 网址、本地 .torrent 文件（整行是路径，或拖进来的 file:/// 网址）
	magnetRe      = regexp.MustCompile(`(?i)magnet:\?[^\s"'<>，。；！？、（）【】《》「」]+`)
	btihRe        = regexp.MustCompile(`(?i)xt=urn:btih:([0-9a-f]{40}|[a-z2-7]{32})(?:[^0-9a-z]|$)`)
	btmhRe        = regexp.MustCompile(`(?i)xt=urn:btmh:1220([0-9a-f]{64})(?:[^0-9a-f]|$)`) // v2 种子（SHA-256）
	torrentURLRe  = regexp.MustCompile(`(?i)^https?://[^?#]+\.torrent(?:[?#]|$)`)
	torrentPathRe = regexp.MustCompile(`(?im)^[ \t]*["']?((?:[A-Za-z]:[\\/]|/|file:///)[^"'\r\n]*?\.torrent)["']?[ \t]*$`)
	diskHostRe    = regexp.MustCompile(`(?i)^https?://([a-z0-9-]+\.)*(baidu\.com|quark\.cn|123pan\.com|123pan\.cn|123684\.com|123865\.com|123912\.com|123592\.com|mega\.nz|mega\.co\.nz|mega\.io|mypikpak\.com|mypikpak\.net)(:\d+)?(/|$)`)
)

// Detect 从任意文字（例如整段分享文案）里找出所有链接和对应的提取码。
func Detect(text string) DetectResult {
	res := DetectResult{Shares: []Link{}, Direct: []string{}, Unknown: []string{}}
	// 磁力链接里常带着没编码的 Tracker / 网页源地址（&tr=http://…、&xs=https://….torrent）：找普通链接前先把磁力链接盖住
	masked := magnetRe.ReplaceAllStringFunc(text, func(m string) string { return strings.Repeat(" ", len(m)) })
	locs := candRe.FindAllStringIndex(masked, -1)
	consumed := make([]bool, len(locs)+1) // segment i（第 i 个链接之前的文字）里的提取码是否已被前一个链接用掉
	seen := map[string]bool{}

	segment := func(i int) string { // 第 i 个链接之前、上一个链接之后的文字
		start := 0
		if i > 0 {
			start = locs[i-1][1]
		}
		end := len(text)
		if i < len(locs) {
			end = locs[i][0]
		}
		return text[start:end]
	}

	detectTorrents(text, &res, seen)
	for i, loc := range locs {
		raw := strings.TrimRight(text[loc[0]:loc[1]], ".,;:!?)]}>'\"")
		if !strings.HasPrefix(strings.ToLower(raw), "http") {
			raw = "https://" + raw
		}
		link, matched, ok := matchShare(raw)
		if !ok {
			if seen["u:"+raw] {
				continue
			}
			seen["u:"+raw] = true
			if diskHostRe.MatchString(raw) {
				res.Unknown = append(res.Unknown, raw)
			} else {
				res.Direct = append(res.Direct, raw)
			}
			continue
		}

		// 提取码：链接里的 ?pwd= 优先；其次链接后面的文字；最后链接前面（没被上一个链接用掉）的文字
		after := raw[matched:] + segment(i+1)
		if link.Pwd == "" {
			if codes := findCodes(after); len(codes) > 0 {
				link.Pwd = codes[0]
				consumed[i+1] = true
			} else if !consumed[i] {
				if codes := findCodes(segment(i)); len(codes) > 0 {
					link.Pwd = codes[len(codes)-1]
				}
			}
		}
		if link.Provider == Mega && link.Extra["key"] == "" {
			if m := megaKeyRe.FindStringSubmatch(after); m != nil {
				link.Extra["key"] = m[1]
			}
		}

		key := link.Provider + ":" + link.ID + ":" + link.Extra["sub"]
		if seen[key] {
			continue
		}
		seen[key] = true
		link.ProviderName = ProviderName(link.Provider)
		res.Shares = append(res.Shares, link)
	}
	return res
}

// detectTorrents 找出磁力链接和本地种子文件（http 的 .torrent 网址在 matchShare 里认）。
func detectTorrents(text string, res *DetectResult, seen map[string]bool) {
	add := func(l Link) {
		key := l.Provider + ":" + l.ID
		if seen[key] {
			return
		}
		seen[key] = true
		l.ProviderName = ProviderName(l.Provider)
		res.Shares = append(res.Shares, l)
	}
	for _, raw := range magnetRe.FindAllString(text, -1) {
		raw = strings.TrimRight(raw, ".,;:!?)]}>")
		m := btihRe.FindStringSubmatch(raw)
		if m == nil {
			if v2 := btmhRe.FindStringSubmatch(raw); v2 != nil { // 前 40 位就是它在 BT 网络里的编号
				add(Link{Provider: Torrent, ID: strings.ToLower(v2[1][:40]), URL: raw, Extra: map[string]string{"kind": "magnet"}})
			}
			continue
		}
		ih := strings.ToLower(m[1])
		if len(ih) == 32 { // base32 → 十六进制，同一个种子不管哪种写法都是同一个 ID
			b, err := base32.StdEncoding.DecodeString(strings.ToUpper(ih))
			if err != nil {
				continue
			}
			ih = hex.EncodeToString(b)
		}
		add(Link{Provider: Torrent, ID: ih, URL: raw, Extra: map[string]string{"kind": "magnet"}})
	}
	for _, m := range torrentPathRe.FindAllStringSubmatch(text, -1) {
		p := m[1]
		if strings.HasPrefix(strings.ToLower(p), "file:///") {
			u, err := url.Parse(p)
			if err != nil {
				continue
			}
			p = strings.TrimPrefix(u.Path, "/")
			if !filepath.IsAbs(p) { // file:///storage/... 这类（安卓）
				p = u.Path
			}
		}
		p = filepath.Clean(p)
		if st, err := os.Stat(p); err != nil || st.IsDir() {
			continue
		}
		add(Link{Provider: Torrent, ID: TorrentLinkID(p), URL: p, Extra: map[string]string{"kind": "file"}})
	}
}

// TorrentLinkID 给种子网址 / 本地种子文件一个稳定的 ID（磁力链接直接用 infohash）。
func TorrentLinkID(s string) string {
	h := sha1.Sum([]byte(strings.ToLower(s)))
	return "u" + hex.EncodeToString(h[:8])
}

// matchShare 判断是不是网盘分享链接；matched 是链接里被识别部分的长度。
func matchShare(raw string) (Link, int, bool) {
	if torrentURLRe.MatchString(raw) {
		return Link{Provider: Torrent, ID: TorrentLinkID(raw), URL: raw, Extra: map[string]string{"kind": "url"}}, len(raw), true
	}
	pwd := pwdFromQuery(raw)
	if m := baiduRe.FindStringSubmatchIndex(raw); m != nil {
		id := raw[m[2]:m[3]]
		return Link{Provider: Baidu, ID: id, URL: "https://pan.baidu.com/s/" + id, Pwd: pwd}, m[1], true
	}
	if m := baiduInitRe.FindStringSubmatchIndex(raw); m != nil {
		id := "1" + raw[m[2]:m[3]]
		return Link{Provider: Baidu, ID: id, URL: "https://pan.baidu.com/s/" + id, Pwd: pwd}, m[1], true
	}
	if m := quarkRe.FindStringSubmatchIndex(raw); m != nil {
		id := raw[m[2]:m[3]]
		return Link{Provider: Quark, ID: id, URL: "https://pan.quark.cn/s/" + id, Pwd: pwd}, m[1], true
	}
	for _, re := range []*regexp.Regexp{pan123Re, pan123NewRe} {
		if m := re.FindStringSubmatchIndex(raw); m != nil {
			id := raw[m[2]:m[3]]
			return Link{Provider: Pan123, ID: id, URL: "https://www.123pan.com/s/" + id, Pwd: pwd}, m[1], true
		}
	}
	if m := pikpakRe.FindStringSubmatch(raw); m != nil {
		l := Link{Provider: PikPak, ID: m[1], URL: "https://mypikpak.com/s/" + m[1], Pwd: pwd}
		if m[2] != "" {
			l.URL += "/" + m[2]
			l.Extra = map[string]string{"sub": m[2]}
		}
		return l, len(m[0]), true
	}
	if m := megaRe.FindStringSubmatch(raw); m != nil {
		end := len(m[0])
		l := Link{Provider: Mega, ID: m[2], URL: m[0], Extra: map[string]string{
			"kind": strings.ToLower(m[1]), "key": m[3], "sub": m[5],
		}}
		return l, end, true
	}
	if m := megaOldRe.FindStringSubmatch(raw); m != nil {
		kind := "file"
		if m[1] != "" {
			kind = "folder"
		}
		l := Link{Provider: Mega, ID: m[2], URL: m[0], Extra: map[string]string{
			"kind": kind, "key": m[3], "sub": m[4],
		}}
		return l, len(m[0]), true
	}
	return Link{}, 0, false
}

func pwdFromQuery(raw string) string {
	u, err := url.Parse(raw)
	if err != nil {
		return ""
	}
	q := u.Query()
	for _, k := range []string{"pwd", "password", "passcode"} {
		if v := strings.TrimSpace(q.Get(k)); v != "" {
			return v
		}
	}
	return ""
}
