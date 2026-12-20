# os01-packages

OS01 用户态第三方软件的独立配方与隔离构建仓库。每个包在 `packages/<name>/` 下维护上游来源锁定（`source.json`）、声明式配方（`recipe.json`）、构建脚本（`build.mk` / `export.py`）以及必要的配置与补丁。`OS01_BASE` 记录最初迁移基线。

## 维护范围与边界

本仓库维护 9 个第三方用户态/工具库配方，支持 `x86_64-unknown-none` 与 `aarch64-none-elf` 双架构隔离构建：
`busybox`、`doomgeneric`、`dropbear`、`dte`、`lz4`、`mbedtls`、`sqlite3`、`tinycc`、`zstd`。

- **本仓库负责**：校验上游来源、基于校验后的 OS01 SDK 隔离构建候选包树、生成 `candidate-manifest.json`，并将不可变候选归档发布到 GCS（`gs://craton-repo/candidates/<recipes_commit>/<profile>/<sdk_sha256>/`）。
- **OS01 主仓负责**：内核、引导器、原生程序、SDK 导出、`config/packages.lock` 锁定、`.ospkg` 签名发布以及过期候选包的 Lock 感知清理。

## 本地校验与测试

需要 Python 3.9+ 和 Git，以下命令无需联网或初始化子模块：

```sh
python3 check.py
python3 check.py --os01 ../OS01
python3 -m unittest discover -s tests -v
```

## 本地隔离构建示例

准备主仓导出的 SDK（`make pkg-sdk PROFILE=x86_64-clang` 生成 `sdk.json` 与归档）后：

```sh
python3 fetch_sources.py --out build/sources
python3 build.py \
  --sdk /path/to/sdk/sdk.json \
  --package dte \
  --sources-dir build/sources \
  --output-dir build/candidates/x86_64-clang/dte
python3 candidate_manifest.py \
  --sdk /path/to/sdk/sdk.json \
  --platform x86_64-uefi \
  --out build/manifests/candidate-manifest.json
```

## CI 与 GCS 持久化

- `pull_request` / `push (main)`：运行 `check.py` 与全部单元测试（无云端或发布凭证）。
- `workflow_dispatch`（`package-candidates` 环境）：下载并校验 `sdk_bundle_sha256`，解压后从 `sdk.json` 提取 `archive_sha256`，隔离构建全部配方，并通过最小权限 WIF 身份（仅允许写入 `gs://craton-repo/candidates/`）以 `ifGenerationMatch=0` 发布不可变候选归档。
