# TideHaul 构建和发布

TideHaul 使用独立的语义版本，唯一的应用版本号在 `app/__init__.py`。网盘进程的 ping 版本表示引擎接口版本。发布完整源码包，依赖由使用者在本机安装。不要上传本机虚拟环境、网盘二进制、账号文件或下载记录。

## 验证候选提交

使用干净的 Git 检出，安装 Python 3.13、Go 1.27、Node.js 和 [Web 依赖](web/README.md)。激活虚拟环境后，在根目录运行

```sh
python -m compileall -q app web tools
node --check web/static/app.js
python tools/test_core_offline.py
python tools/test_web_offline.py
cd pan
go vet -mod=readonly -tags nowebtorrent,purego_utp ./...
go test -mod=readonly -tags nowebtorrent,purego_utp ./...
go build -mod=readonly -tags nowebtorrent,purego_utp -trimpath -ldflags '-s -w' -o ../build/ ./cmd/pan-engine
cd ..
python tools/check_engine.py
python tools/source_archive.py
```

检查每一步的退出状态。CI 在三个系统运行相同检查，使用只读权限，不上传产物。Web 测试使用回环 HTTP 模拟媒体，核对解析、下载字节和历史。引擎检查启动真实子进程并在本地识别分享链接。两者均不证明外部站点、账号登录或实际 BT 传输可用。

## 人工发布

1. 在 PR 更新版本、变更日期、来源和兼容性说明。对照最终提交审查代码、工作流、依赖和许可证，确认没有密钥、用户数据或外部发布目标。等待独立批准和三平台检查全部通过后再合并。
2. 在本仓库已审查的 main 提交重新执行以上步骤。解压 `dist/TideHaul-<版本>-source.zip`，在独立目录按文档安装并启动，逐平台手测浏览器、授权样本、暂停恢复与退出。记录系统、提交和未覆盖项目。
3. 核对 `.zip.sha256` 及包内 GPLv3、署名和完整可构建源码。确认发布授权后，在 **VailElla/TideHaul** 为该提交创建对应的 `v<版本>` 标签和 GitHub Release 草稿，附源码包、校验文件、变更记录和测试范围。复核目标、标签及附件后再手动发布。没有自动发布或镜像同步。
