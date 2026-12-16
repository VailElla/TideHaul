# TideHaul 构建和发布

应用版本只在 `app/__init__.py` 定义。网盘进程的 ping 版本是引擎接口版本。不要上传本机虚拟环境、账号文件、下载记录或未审查的二进制。

## 验证候选提交

使用干净的 Git 检出、Python 3.13 独立虚拟环境、Go 1.27、Node.js 和 Chrome。激活虚拟环境后从根目录运行，逐步检查退出状态：

```sh
python -m pip install -r tools/packaging.txt
python -m compileall -q app web tools
node --check web/static/app.js
python tools/test_core_offline.py
python tools/test_web_offline.py
cd pan
go vet -mod=readonly -tags nowebtorrent,purego_utp ./...
go test -mod=readonly -tags nowebtorrent,purego_utp ./...
go build -mod=readonly -tags nowebtorrent,purego_utp -trimpath -ldflags '-s -w -buildid=' -o ../build/ ./cmd/pan-engine
cd ..
python tools/check_engine.py
python tools/source_archive.py
python tools/package.py
python -m pip install playwright==1.66.0
# 将参数替换成刚构建的本机平台包，同目录保留 .sha256
python tools/check_package.py dist/TideHaul-0.3.0-macos-arm64.tar.gz
```

源码包只取自 Git 提交；在已解压的源码中重建平台包时跳过 `source_archive.py`。平台包收录原生引擎、Web 资源、Python 依赖、GPLv3 和第三方声明。只读 CI 在 PR、main 推送和手动运行时自动构建并验收三个平台包，在 Linux 上传源码包，制品保留 14 天。脚本在临时目录校验解压、启动服务和引擎，并用独立 Chrome 会话解析回环样本、暂停和继续，检查字节及历史，并在 320 像素宽的窗口取回成品。另验共享模式的 Host、Origin、具体错误显示和附件取回。测试不涉及外部账号、真实网盘或 BT 传输。

## 人工发布

1. 在 PR 说明版本、变更日期、来源和兼容性。独审最终代码、工作流、依赖和许可证，确认没有密钥、用户数据或外部发布目标。独立批准及三平台检查全部通过后再合并。
2. 核对合并后的 main 提交与 Actions 运行 SHA，只采用该次全绿的 `portable-*` 与 `source` 制品。核验四份 SHA-256 和包内许可证、署名、完整可构建源码；独立解压源码并安装启动。结合三个平台浏览器验收结果手测可用平台，记录系统、提交与未覆盖项目。
3. 确认授权后，在 **VailElla/TideHaul** 的该 main 提交创建 `v<版本>` 标签与 GitHub Release 草稿，附四个包、对应校验文件、变更、平台限制和测试范围。复核目标、标签和附件后手动正式发布，不自动发布或同步镜像。重新下载附件，复核已发布字节并在可用平台启动验证。
