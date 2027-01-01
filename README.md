# os01-packages

OS01 用户态第三方软件的独立配方与增量构建仓库。每个包在 `packages/<name>/` 下维护上游来源锁定（`source.json`）、声明式配方（`recipe.json`）、构建脚本（`build.mk` / `export.py`）以及配置与补丁。

## 维护范围与边界

本仓库维护 13 个第三方用户态/工具库配方，支持 `x86_64-unknown-none` 与 `aarch64-none-elf` 双架构隔离构建：
`ag`、`busybox`、`curl`、`doomgeneric`、`dropbear`、`dte`、`lz4`、`mbedtls`、`pcre2`、`sqlite3`、`tinycc`、`zlib`、`zstd`。

- **本仓库负责**：校验上游来源、按单包输入键（`input_key`）增量构建、将不可变输出归档与单包构建记录发布到 GCS `pkg-cache/`，并更新 `pkg-cache/latest/<profile>.json`。
- **OS01 主仓负责**：内核、引导器、原生程序、SDK 自动发布（`gs://craton-repo/sdk/<profile>/latest.json`）、按需回源预构建包、`make pkg-lock-sync` 锁同步、`.ospkg` 签名发布以及引用计数 GC。

## 目标程序链接

ag、BusyBox、Dropbear、dte、SQLite3 和 TinyCC 的交叉构建使用 OS01 SDK 的 `usr/lib/user-dynamic.mk`。最终链接用 `$(OS01_DYNAMIC_LDFLAGS)`、目标对象和 `-lc`，需要数学函数时追加 `-lm`。运行时由 `libc` 包提供 `/lib/ld.so`、`/lib/libc.so` 和 `/lib/libm.so`。构建这些配方时应使用包含该 Makefile 片段和两个共享库的 SDK。TinyCC 随包提供的目标系统开发环境使用静态归档。

## GCS 单包内容寻址布局

```text
gs://craton-repo/pkg-cache/
├── objects/sha256/<output_digest>            # 不可变 USTAR 输出包（与 OS01 ~/.cache/os01/objects/sha256 同格式）
├── by-key/<profile>/<package>/<input_key>.json  # 单包构建记录（不绑定整仓 recipes_commit）
└── latest/<profile>.json                     # 各包最新摘要指针（供 OS01 make pkg-lock-sync 消费）
```

`input_key` 仅由当前包自身的 `recipe_digest`、`source_digest`、`sdk_sha256`、`target`、`abi`、`platform` 决定。修改 README 或单个包时，其余未变包在 CI 中直接命中缓存 0 秒跳过，不会被重建或退役。

## 本地校验与测试

```sh
python3 check.py
python3 check.py --os01 ../OS01
python3 -m unittest discover -s tests -v
```

## CI 自动增量构建

- `pull_request` / `push (main)`：运行 `check.py` 与单元测试；合入 `main` 后自动执行双架构增量构建，跳过未变包并仅上传变更包到 GCS `pkg-cache/`。
- `workflow_dispatch`：仅需可选参数 `profile`（默认 `all` 双架构）、`packages`（默认空 = 全量检查、按需跳过）、`sdk_sha256`（默认空 = 自动解析 `sdk/<profile>/latest.json`）与 `force_rebuild`。
