package pikpak

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"pandl/internal/engine"
	"pandl/internal/share"
)

// 登录以后的下载：先把文件转存到用户自己的网盘，从自己网盘里下，下完把那一份放进回收站。
//
// 只放进回收站、不彻底删：授权页上写明「管理文件」只到「删除到回收站」，「永久删除」是单独一项，不给本软件这样自己登记的程序。
// 好处是万一弄错还能找回来；坏处是回收站也占空间，免费账号（6 GB）要时不时自己清空。

// tempDirName 是你网盘里存放临时转存文件的文件夹。
const tempDirName = "PanDL临时转存（可删除）"

// 残留文件超过多久没被任何任务引用就清理掉。同一个账号的手机版、电脑版共用这个文件夹，互相看不到对方在下什么，
// 免费账号限速以后一个文件能下大半天，所以给得比较宽。
const sweepAge = 24 * time.Hour

// maxBatch 是一次最多转存几个文件。
const maxBatch = 100

// 隔多久看一次转存好了没有、一共等多久（测试时改短）。
var (
	pollEvery = time.Second
	pollMax   = 3 * time.Minute
)

// own 是自己网盘里的文件。
type own struct {
	file
	Changed string `json:"modified_time"`
	Phase   string `json:"phase"`
	Trashed bool   `json:"trashed"`
	Links   map[string]struct {
		URL string `json:"url"`
	} `json:"links"`
}

// original 返回原文件的下载地址（有的是 http 开头，同一个地址换成 https 也能下）。
func (f *own) original() string {
	u := f.Links["application/octet-stream"].URL
	if u == "" {
		u = f.link()
	}
	if rest, ok := strings.CutPrefix(u, "http://"); ok {
		u = "https://" + rest
	}
	return u
}

// from 看这个文件是不是从分享里的 ts 转存来的。
func (f *own) from(ts taskSource) bool {
	var p struct {
		Share string `json:"original_share_id"`
		File  string `json:"original_file_id"`
	}
	_ = json.Unmarshal(f.Params, &p)
	return p.File != "" && p.File == ts.File && p.Share == ts.Share
}

// same 看内容是不是一模一样（列表里没写从哪里转存来的时候用）。
func (f *own) same(ts taskSource) bool {
	return len(ts.Hash) == 40 && strings.EqualFold(f.Hash, ts.Hash) && int64(f.Size) == ts.Size
}

// plan 记着这次运行里哪些文件多半要转存、哪些已经存好了。PikPak 的免费账号每天只能转存几次，一次可以存很多个文件，
// 所以轮到一个文件要转存时，把同一个分享里排在后面的也一起存好。
type plan struct {
	mu   sync.Mutex
	want []taskSource
	done map[string]string // 账号 + 分享 + 文件 → 自己网盘里那一份的 ID
}

func planKey(user, shareID, file string) string { return user + "\n" + shareID + "\n" + file }

// add 记下加进了下载列表、多半要转存的文件。
func (p *plan) add(ts taskSource) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.want = append(p.want, ts)
}

// drop 在文件下完、任务删掉以后调用：不再跟着别的文件一起转存。返回已经存好、用不着了的那一份，清理掉以后再 forget
// （先忘掉的话，清理时正好连不上，以后就没人记得它了）。
func (p *plan) drop(user string, ts taskSource) string {
	p.mu.Lock()
	defer p.mu.Unlock()
	for i, w := range p.want {
		if w.Share == ts.Share && w.File == ts.File {
			p.want = append(p.want[:i:i], p.want[i+1:]...)
			break
		}
	}
	return p.done[planKey(user, ts.Share, ts.File)]
}

// forget 忘掉存好的那一份（它没了）。
func (p *plan) forget(user string, ts taskSource) {
	p.mu.Lock()
	defer p.mu.Unlock()
	delete(p.done, planKey(user, ts.Share, ts.File))
}

func (p *plan) copy(user string, ts taskSource) string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.done[planKey(user, ts.Share, ts.File)]
}

// saved 记下一次转存的结果（分享里的文件 ID → 自己网盘里那一份的 ID）。
func (p *plan) saved(user, shareID string, copies map[string]string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.done == nil {
		p.done = map[string]string{}
	}
	for file, id := range copies {
		p.done[planKey(user, shareID, file)] = id
	}
}

// batch 返回这次要转存的文件：ts 排第一，后面是同一个分享里还没存、网盘也放得下的。free 是剩余空间，-1 = 不知道（那就只存 ts）。
func (p *plan) batch(user string, ts taskSource, free int64) []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	ids := []string{ts.File}
	free -= ts.Size
	seen := map[string]bool{ts.File: true}
	for _, w := range p.want {
		if w.Share == ts.Share && w.Pwd == ts.Pwd && !seen[w.File] && w.Size <= free && len(ids) < maxBatch &&
			p.done[planKey(user, w.Share, w.File)] == "" {
			seen[w.File] = true
			ids = append(ids, w.File)
			free -= w.Size
		}
	}
	return ids
}

// space 是网盘空间。
type space struct{ free, total, trash int64 }

func (c *client) space(ctx context.Context) (space, error) {
	var r struct {
		Quota struct {
			Limit     num  `json:"limit"`
			Usage     num  `json:"usage"`
			Trash     num  `json:"usage_in_trash"`
			Unlimited bool `json:"is_unlimited"`
		} `json:"quota"`
	}
	if err := c.drive(ctx, http.MethodGet, "/drive/v1/about", nil, nil, &r); err != nil {
		return space{free: -1}, err
	}
	q := r.Quota
	if q.Unlimited {
		return space{free: 1 << 60, trash: int64(q.Trash)}, nil
	}
	if q.Limit <= 0 {
		return space{free: -1}, errors.New("PikPak 没有返回容量")
	}
	return space{free: max(0, int64(q.Limit-q.Usage)), total: int64(q.Limit), trash: int64(q.Trash)}, nil
}

func kindOf(err error) string {
	var ae *apiError
	if errors.As(err, &ae) {
		return strings.ToLower(ae.Kind)
	}
	return ""
}

// refused：PikPak 明确说了不行（不是网络不通、服务器忙）。
func refused(err error) bool {
	var ae *apiError
	return errors.As(err, &ae) && ae.Status < 500 && ae.Status != http.StatusTooManyRequests
}

// lostLogin：换令牌时 PikPak 明确说这份登录不能用了（invalid_grant 这一类）。要验证码、太频繁、地区不让用这些拒绝不算：
// 算错了用户要白登录一次。
func lostLogin(err error) bool {
	k := kindOf(err)
	return strings.HasPrefix(k, "invalid_") || k == "unauthorized_client" || k == "unauthenticated"
}

// gone：文件不在了。
func gone(err error) bool {
	k := kindOf(err)
	return k == "file_not_found" || k == "not_found" || k == "task_not_found"
}

// 转存、下载时 PikPak 会给的几种明确的拒绝。
const (
	kindFull  = "file_space_not_enough"
	kindOwn   = "file_restore_own"
	kindTimes = "daily_create_limit" // task_daily_create_limit、daily_create_limit_free……
)

// driveErr 把转存、下载时常见的错误换成用户看得懂的话。重试也没用的标成 Permanent。
func driveErr(err error) error {
	switch k := kindOf(err); {
	case k == "":
		return err
	case k == kindFull:
		return engine.ErrFull
	case k == kindOwn:
		return errOwnShare
	case strings.Contains(k, kindTimes):
		return engine.Permanent(errors.New("PikPak 免费账号每天能转存的次数今天用完了，北京时间 0 点恢复：明天再点「重试」，或者给 PikPak 开会员"))
	case strings.Contains(k, "size_exceeded") || strings.Contains(k, "quota_exceeded") || strings.Contains(k, "traffic"):
		return engine.Permanent(errors.New("PikPak 账号的流量用完了：免费账号的每日流量北京时间 0 点恢复，明天再点「重试」，或者给 PikPak 开会员"))
	case k == "permission_denied" || k == "insufficient_scope":
		return engine.Permanent(errors.New("PikPak 不让本软件操作你的网盘（授权时「管理文件」没有勾上，或者授权被收回了）：在设置里退出 PikPak，重新登录一次"))
	}
	return err
}

// fullText 是空间不够时给用户看的说明。busy 是正在下的临时文件占了多少（下完也是进回收站）。
func fullText(need int64, s space, busy int64) string {
	if s.total > 0 && need > s.total {
		return fmt.Sprintf("这个文件（%s）比你 PikPak 网盘的总容量（%s）还大，没法先转存再下载，要先给网盘扩容",
			engine.HumanSize(need), engine.HumanSize(s.total))
	}
	t := "PikPak 网盘剩余空间不足"
	known := s.free >= 0 && s.free < need // 查到的明明够、转存时却说不够：查到的数不准，不说
	if known {
		t += fmt.Sprintf("：这个文件 %s，你的网盘只剩 %s", engine.HumanSize(need), engine.HumanSize(s.free))
	}
	t += "。下载前要先临时转存到你的网盘。"
	if known && s.free+s.trash >= need {
		return t + fmt.Sprintf("回收站里还占着 %s（下完的临时文件会放在那里）：在 PikPak 的 App 或网页里清空回收站，再点「重试」",
			engine.HumanSize(s.trash))
	}
	if known && s.free+s.trash+busy >= need {
		return t + "等前面的文件下完，在 PikPak 的 App 或网页里清空回收站（下完的临时文件会放在那里，也占空间），再点「重试」"
	}
	t += "在 PikPak 的 App 或网页里删掉一些文件，再清空回收站（回收站也占空间）"
	if known {
		t += fmt.Sprintf("，腾出至少 %s", engine.HumanSize(need-s.free))
	}
	return t + "，再点「重试」"
}

func sleep(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

func (c *client) user() string {
	acc, _ := c.accounts.Get(share.PikPak)
	return acc.UID
}

// viaDrive 转存到自己网盘，再从那里下。
func (r *Resolver) viaDrive(ctx context.Context, ts taskSource) (*engine.Source, error) {
	engine.ReportPhase(ctx, "正在转存到你的 PikPak 网盘")
	left := space{free: -1}
	var ready string // 已经有的那一份
	var stop error
	err := r.space.Save(ctx, ts.Size,
		func(ctx context.Context) (int64, error) {
			if ready, stop = r.existing(ctx, &ts); ready != "" || stop != nil {
				return ts.Size, nil // 不用再占地方
			}
			s, err := r.c.space(ctx)
			left = s
			return s.free, err
		},
		func(ctx context.Context) (string, error) {
			id, err := ready, stop
			if id == "" && err == nil {
				id, err = r.save(ctx, &ts, left.free)
			}
			ts.Temp = id
			return id, err
		}, func() {})
	if errors.Is(err, errOwnShare) { // 自己的分享：文件本来就在自己网盘里。不记 Temp，下完不会去动你的原文件
		return r.fromDrive(ctx, ts, ts.File, nil)
	}
	if errors.Is(err, engine.ErrFull) {
		return nil, engine.Permanent(errors.New(fullText(ts.Size, left, r.space.Busy())))
	}
	if err != nil {
		return nil, err
	}
	ts.Task, ts.Asked = "", 0
	persist, _ := json.Marshal(ts)
	if err := engine.PersistSource(ctx, persist); err != nil {
		return &engine.Source{Persist: persist}, err
	}
	src, err := r.fromDrive(ctx, ts, ts.Temp, persist)
	if err != nil {
		return &engine.Source{Persist: persist}, err // 临时文件的 ID 留在任务里：重试时接着用，删任务时清理
	}
	return src, nil
}

// errOwnShare：自己的分享，PikPak 不让转存。
var errOwnShare = errors.New("这是你自己的分享")

// existing 找已经有的那一份：上次转存到一半的、同一个分享里别的文件转存时一起存好的、上次运行时存好还没下的。没有时返回空。
func (r *Resolver) existing(ctx context.Context, ts *taskSource) (string, error) {
	if id, err := r.resume(ctx, ts); id != "" || err != nil {
		return id, err
	}
	if id := r.c.plan.copy(r.c.user(), *ts); id != "" {
		return id, nil
	}
	dir, err := r.tempDir(ctx, false)
	if err != nil || dir == "" {
		return "", unlessRefused(err)
	}
	files, err := r.c.list(ctx, dir, false)
	same := ""
	for _, f := range files {
		if f.isDir() || f.Trashed {
			continue
		}
		if f.from(*ts) {
			return f.ID, nil
		}
		if f.same(*ts) {
			same = f.ID
		}
	}
	if same != "" {
		return same, nil
	}
	return "", unlessRefused(err)
}

// unlessRefused：PikPak 明确回了错误时当作没有（再存一份就是），网络不通时原样返回（不要多存一份）。
func unlessRefused(err error) error {
	if refused(err) {
		return nil
	}
	return err
}

// keep 记下转存到哪一步了：请求发出去以后断网、软件被关，下次还能找到那一份。
func (ts *taskSource) keep(ctx context.Context, task string, asked int64) error {
	ts.Task, ts.Asked = task, asked
	raw, _ := json.Marshal(*ts)
	return engine.PersistSource(ctx, raw)
}

// save 转存 ts（同一个分享里后面要下的也一起存），返回 ts 在自己网盘里那一份的 ID。
func (r *Resolver) save(ctx context.Context, ts *taskSource, free int64) (string, error) {
	var o opened // 用登录的账号重新打开一次分享：密码令牌可能和打开它的人绑着
	q := url.Values{"share_id": {ts.Share}, "pass_code": {ts.Pwd}, "limit": {"1"}}
	if err := r.c.drive(ctx, http.MethodGet, "/drive/v1/share", q, nil, &o); err != nil {
		return "", driveErr(err)
	}
	if err := o.err(); err != nil {
		return "", permanentIfGone(err)
	}
	ids := r.c.plan.batch(r.c.user(), *ts, free)
	for {
		id, err := r.restore(ctx, ts, o.PassToken, ids)
		if !refused(err) { // 存好了；或者网络不通、服务器忙，等会儿自动重试时先看看存进去没有
			return id, err
		}
		if k := kindOf(err); len(ids) > 1 && k != kindOwn && !strings.Contains(k, kindTimes) {
			ids = ids[:1] // 一起存不行（别的文件有问题，或者加起来放不下）：只存这一个
			continue
		}
		if e := driveErr(err); e != err { //nolint:errorlint // 看有没有换成别的说法
			return "", e
		}
		return "", engine.Permanent(fmt.Errorf("转存到你的 PikPak 网盘没有成功。%w", err)) // 自动重试只会白白用掉转存次数
	}
}

// restore 转存 ids（第一个是 ts），等它做完，返回 ts 那一份的 ID。
func (r *Resolver) restore(ctx context.Context, ts *taskSource, pass string, ids []string) (string, error) {
	// 时间按服务器的算（本机时间可能不准），下次拿它和转存任务的时间比
	asked := time.Now().Add(time.Duration(r.c.skew.Load()) * time.Millisecond).Unix()
	if err := ts.keep(ctx, "", asked); err != nil {
		return "", err
	}
	var res struct {
		status
		Task   string `json:"restore_task_id"`
		Params traced `json:"params"`
	}
	err := r.c.drive(ctx, http.MethodPost, "/drive/v1/share/restore", nil, map[string]any{"share_id": ts.Share,
		"pass_code_token": pass, "file_ids": ids, "params": map[string]string{"trace_file_ids": strings.Join(ids, ",")}}, &res)
	if err == nil {
		err = permanentIfGone(res.err())
	}
	if refused(err) || engine.IsPermanent(err) { // 明确说了不行：没有存进去
		_ = ts.keep(ctx, "", 0)
	}
	if err != nil {
		return "", err
	}
	if m := res.Params.copies(); m[ts.File] != "" { // 当场就存好了
		return r.arrived(ctx, *ts, m), nil
	}
	if res.Task == "" {
		return "", errors.New("PikPak 转存没有返回任务编号")
	}
	if err := ts.keep(ctx, res.Task, asked); err != nil {
		return "", err
	}
	return r.wait(ctx, ts)
}

// arrived 记下存好的几份，挪进临时文件夹，返回 ts 那一份的 ID。
func (r *Resolver) arrived(ctx context.Context, ts taskSource, copies map[string]string) string {
	r.c.plan.saved(r.c.user(), ts.Share, copies)
	ids := make([]string, 0, len(copies))
	for _, id := range copies {
		ids = append(ids, id)
	}
	r.tidy(ctx, ids)
	return copies[ts.File]
}

// traced 是转存任务的 params：做完以后 trace_file_ids 里写着「分享里的文件 ID → 转存出来的 ID」（一段 JSON 文字，也可能直接是对象），
// 做完以前是请求里写的那几个文件 ID。
type traced struct {
	Files  json.RawMessage `json:"trace_file_ids"`
	Detail string          `json:"error_detail"`
}

func (p traced) copies() map[string]string {
	raw := p.Files
	var text string
	if json.Unmarshal(raw, &text) == nil {
		raw = json.RawMessage(text)
	}
	var all map[string]string
	_ = json.Unmarshal(raw, &all)
	out := map[string]string{}
	for from, to := range all {
		if to != "" && to != from {
			out[from] = to
		}
	}
	return out
}

type task struct {
	ID      string `json:"id"`
	Phase   string `json:"phase"`
	Message string `json:"message"`
	Created string `json:"created_time"`
	Params  traced `json:"params"`
}

// wait 等转存任务做完，返回 ts 那一份的 ID。任务没做成时返回 apiError。
func (r *Resolver) wait(ctx context.Context, ts *taskSource) (string, error) {
	every := pollEvery
	for end := time.Now().Add(pollMax); ; every = min(every*3/2, 5*pollEvery) {
		var t task
		err := r.c.drive(ctx, http.MethodGet, "/drive/v1/tasks/"+url.PathEscape(ts.Task), nil, nil, &t)
		var ae *apiError
		if err != nil && (refused(err) || !errors.As(err, &ae)) { // 服务器忙就再问
			return "", err
		}
		switch t.Phase {
		case "PHASE_TYPE_ERROR":
			_ = ts.keep(ctx, "", 0) // 这次没存成，重试时重新转存
			kind := t.Params.Detail
			if kind == "" {
				kind = "restore_failed"
			}
			return "", &apiError{Kind: kind, Desc: t.Message}
		case "PHASE_TYPE_COMPLETE":
			if m := t.Params.copies(); m[ts.File] != "" {
				return r.arrived(ctx, *ts, m), nil
			}
			_ = ts.keep(ctx, "", 0)
			return "", &apiError{Kind: "restore_failed", Desc: "转存做完了，但里面没有这个文件"}
		}
		if time.Now().After(end) {
			return "", errors.New("PikPak 转存还没做完，过一会儿会接着等")
		}
		if err := sleep(ctx, every); err != nil {
			return "", err
		}
	}
}

// resume 接着上次没等到结果的转存：有任务编号就接着等；只知道发过请求的（断网、软件被关），到最近的转存任务里找，
// 免得存两份、还留下一份没人管。没有、或者那次没存成时返回空。
func (r *Resolver) resume(ctx context.Context, ts *taskSource) (string, error) {
	if ts.Task == "" && ts.Asked == 0 {
		return "", nil
	}
	if ts.Task == "" {
		var l struct {
			Tasks []task `json:"tasks"`
		}
		err := r.c.drive(ctx, http.MethodGet, "/drive/v1/tasks", url.Values{"type": {"restore"}, "limit": {"100"}}, nil, &l)
		if err := unlessRefused(err); err != nil {
			return "", err
		}
		for _, t := range l.Tasks {
			at, err := time.Parse(time.RFC3339, t.Created)
			if t.ID != "" && strings.Contains(string(t.Params.Files), ts.File) && err == nil && at.Unix() >= ts.Asked-120 {
				ts.Task = t.ID
				break
			}
		}
	}
	if ts.Task != "" {
		id, err := r.wait(ctx, ts)
		if !refused(err) {
			return id, err
		}
	}
	ts.Task, ts.Asked = "", 0
	return "", nil
}

// tidy 把转存出来的文件挪进临时文件夹：转存只会放进 PikPak 默认的文件夹，和你自己存的混在一起不好认，清理残留也要靠这个文件夹。
// 挪不了不要紧，照样能下、能清理。
func (r *Resolver) tidy(ctx context.Context, ids []string) {
	for attempt := 0; ; attempt++ {
		dir, err := r.tempDir(ctx, true)
		if err == nil {
			err = r.c.drive(ctx, http.MethodPost, "/drive/v1/files:batchMove", nil,
				map[string]any{"ids": ids, "to": map[string]string{"parent_id": dir}}, nil)
		}
		if err == nil || ctx.Err() != nil {
			return
		}
		r.mu.Lock()
		r.dir = "" // 文件夹可能被你删了：重新找、找不到就新建
		r.mu.Unlock()
		if attempt > 0 || kindOf(err) == "" {
			log.Printf("把 PikPak 临时文件挪进「%s」失败：%v", tempDirName, err)
			return
		}
	}
}

// fromDrive 取自己网盘里那一份的下载地址。
func (r *Resolver) fromDrive(ctx context.Context, ts taskSource, id string, persist json.RawMessage) (*engine.Source, error) {
	engine.ReportPhase(ctx, "正在获取下载地址")
	for end := time.Now().Add(pollMax); ; {
		var f own
		if err := r.c.drive(ctx, http.MethodGet, "/drive/v1/files/"+url.PathEscape(id), url.Values{"usage": {"FETCH"}}, nil, &f); err != nil {
			return nil, driveErr(err)
		}
		if f.Trashed {
			return nil, &apiError{Kind: "file_not_found", Desc: "文件在回收站里", Status: http.StatusNotFound}
		}
		if m := f.Audit.Message; f.Audit.Status != "" && f.Audit.Status != "STATUS_OK" && m != "" {
			return nil, engine.Permanent(fmt.Errorf("PikPak 不让下载这个文件：%s", m))
		}
		if link := f.original(); link != "" && (f.Phase == "" || f.Phase == "PHASE_TYPE_COMPLETE") {
			src := source(link, ts)
			src.Persist = persist
			return src, nil
		}
		if time.Now().After(end) {
			return nil, errors.New("PikPak 还没把转存的文件准备好，过一会儿再试")
		}
		if err := sleep(ctx, 2*pollEvery); err != nil {
			return nil, err
		}
	}
}

// list 列出自己网盘里某个文件夹（空 = 根目录）。出错时也返回已经列出来的。
func (c *client) list(ctx context.Context, parent string, dirs bool) ([]own, error) {
	filter := `{"trashed":{"eq":false}}`
	if dirs {
		filter = `{"trashed":{"eq":false},"kind":{"eq":"drive#folder"}}`
	}
	var out []own
	for page, token := 0, ""; page < 50; page++ {
		var r struct {
			Files []own  `json:"files"`
			Next  string `json:"next_page_token"`
		}
		q := url.Values{"parent_id": {parent}, "limit": {"200"}, "filters": {filter}, "page_token": {token}}
		if err := c.drive(ctx, http.MethodGet, "/drive/v1/files", q, nil, &r); err != nil {
			return out, err
		}
		out = append(out, r.Files...)
		if r.Next == "" || r.Next == token {
			break
		}
		token = r.Next
	}
	return out, nil
}

// tempDir 找到（或创建）临时文件夹，返回它的 ID。
func (r *Resolver) tempDir(ctx context.Context, create bool) (string, error) {
	user := r.c.user()
	r.mu.Lock()
	id, who := r.dir, r.dirUser
	r.mu.Unlock()
	if id != "" && who == user {
		return id, nil
	}
	dirs, err := r.c.list(ctx, "", true)
	if err != nil {
		return "", err
	}
	id = ""
	for _, d := range dirs {
		if d.isDir() && d.Name == tempDirName && !d.Trashed {
			id = d.ID
			break
		}
	}
	if id == "" && create {
		var res struct {
			File own `json:"file"`
		}
		if err := r.c.drive(ctx, http.MethodPost, "/drive/v1/files", nil,
			map[string]string{"kind": "drive#folder", "name": tempDirName, "parent_id": ""}, &res); err != nil {
			return "", err
		}
		if id = res.File.ID; id == "" {
			return "", errors.New("PikPak 没有返回新文件夹的 ID")
		}
	}
	r.mu.Lock()
	r.dir, r.dirUser = id, user
	r.mu.Unlock()
	return id, nil
}

// trash 把文件放进回收站。
func (r *Resolver) trash(ctx context.Context, ids ...string) error {
	err := r.c.drive(ctx, http.MethodPost, "/drive/v1/files:batchTrash", nil, map[string]any{"ids": ids}, nil)
	if gone(err) {
		return nil // 已经不在了
	}
	return driveErr(err)
}

// Finish 清理临时转存的文件（下载完成或任务被删除时调用）。
func (r *Resolver) Finish(ctx context.Context, raw json.RawMessage) error {
	var ts taskSource
	if json.Unmarshal(raw, &ts) != nil {
		return nil
	}
	if early := r.c.plan.drop(r.c.user(), ts); ts.Temp == "" {
		ts.Temp = early // 和别的文件一起存好了，还没轮到就删了任务（或者最后没用上）
	}
	if ts.Temp == "" { // 转存到一半就删了任务：那一份可能已经存好了
		id, err := r.resume(ctx, &ts)
		if err != nil {
			return err
		}
		if ts.Temp = id; id == "" {
			return nil
		}
	}
	if err := r.trash(ctx, ts.Temp); err != nil {
		return err // 没登录、连不上：留着，以后再清理
	}
	r.c.plan.forget(r.c.user(), ts)
	return nil
}

// Sweep 把临时文件夹里没有任务要用、而且放了很久的残留文件放进回收站。
func (r *Resolver) Sweep(ctx context.Context, referenced []json.RawMessage) error {
	if !r.c.loggedIn() {
		return nil
	}
	dir, err := r.tempDir(ctx, false)
	if err != nil || dir == "" {
		return err
	}
	var refs []taskSource
	for _, raw := range referenced {
		var ts taskSource
		if json.Unmarshal(raw, &ts) == nil {
			refs = append(refs, ts)
		}
	}
	files, err := r.c.list(ctx, dir, false)
	if err != nil {
		return err
	}
	var stale []string
	for _, f := range files {
		if f.isDir() || f.Trashed || !f.old(time.Now().Add(-sweepAge)) {
			continue
		}
		used := false
		for _, ts := range refs { // 和别的文件一起存好、还没轮到下的，任务里还没记它的 ID
			used = used || ts.Temp == f.ID || f.from(ts) || f.same(ts)
		}
		if !used {
			stale = append(stale, f.ID)
		}
	}
	if len(stale) == 0 {
		return nil
	}
	return r.trash(ctx, stale...)
}

// old 看文件是不是在 t 以前就放在那里了（几个时间里最晚的那个，有一个看不懂就当不是）。
func (f *own) old(t time.Time) bool {
	for _, s := range []string{f.Created, f.Changed} {
		if at, err := time.Parse(time.RFC3339, s); s != "" && (err != nil || at.After(t)) {
			return false
		}
	}
	return f.Created != ""
}

// freeVideo：没登录的人能看全多长的视频（秒）。
const freeVideo = 120

// partial 看列表里的文件是不是不登录下不全（只用来提前提醒、决定哪些一起转存；真正给不给，下载时再问服务器）。
// 看的是文件类型，和大小没关系：实测 18 KB 的图片、126 KB 的声音给，5 KB 的字幕不给。
func (f *file) partial() bool {
	switch kind, _, _ := strings.Cut(f.Mime, "/"); kind {
	case "", "image", "audio":
		return false
	case "video":
		var p struct {
			Duration num `json:"duration"` // 刚上传、PikPak 还没看过的没有
		}
		_ = json.Unmarshal(f.Params, &p)
		return p.Duration > freeVideo
	}
	return true
}

// affects 看这么大的文件里有没有不登录下不全的（界面问的时候只给大小）。
func (s *session) affects(size int64) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, f := range s.files {
		if int64(f.Size) == size && f.partial() {
			return true
		}
	}
	return false
}

// Stage 说明下载前要登录、要先转存，网盘还剩多少（实现 share.Stager，界面用它提前提醒）。
func (s *session) Stage(ctx context.Context) (share.Stage, error) {
	st := share.Stage{Drive: "PikPak 网盘", Free: -1, Affects: s.affects}
	acc, ok := s.c.accounts.Get(share.PikPak)
	gone := s.c.accounts.Expired(share.PikPak)
	if !ok || acc.Token == "" || gone {
		st.Login = "PikPak 只给没登录的人图片、音频和两分钟以内的视频，再长的视频只给前面一部分，字幕、文档、压缩包这些不给。" +
			"登录后会先转存到你的 PikPak 网盘，再下完整的"
		st.LoginDirs = "文件夹里两分钟以上的视频、字幕、文档、压缩包这些，要登录 PikPak 才能下全（图片、音频和短视频不用登录）"
		if gone {
			const again = "。之前的 PikPak 登录已经失效，要重新登录"
			st.Login += again
			st.LoginDirs += again
		}
		return st, nil
	}
	st.Need, st.Why = true, "两分钟以上的视频、字幕、文档、压缩包这些会先临时转存到你的 PikPak 网盘"
	st.After = "下完放进 PikPak 的回收站（回收站也占空间，满了要自己清空）"
	st.Room = "在 PikPak 的 App 或网页里删掉一些文件、清空回收站"
	if !acc.IsVIP {
		st.Slow = "PikPak 免费账号每天只有 5 GB 的全速流量给本软件这样的第三方用，超过后约 100 KB/s"
	}
	sp, err := s.c.space(ctx)
	if err != nil {
		return st, err
	}
	st.Free, st.Total = sp.free, sp.total
	return st, nil
}
