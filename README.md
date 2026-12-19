# os01-packages

OS01 用户态第三方软件的独立配方仓库。每个包在 `packages/<name>/source.json` 中锁定上游 Git 提交或源码归档的 SHA-256。`OS01_BASE` 记录导入基线，对应 [aagu/OS01](https://github.com/aagu/OS01) 的提交。

## 检查来源

使用 Python 3.9+ 和 Git，以下检查无需联网或初始化任何子模块。

```sh
python3 check.py
python3 check.py --os01 ../OS01
```

第二条命令与本机 OS01 的 HEAD 比较，可用于迁移期间发现版本漂移。它只读取 Git 对象，不检查未提交的修改。更新上游版本时同步审查 OS01 的补丁、配置和构建适配，再更新对应包的来源记录。

## 边界

这里维护 BusyBox、DoomGeneric、Dropbear、dte、LZ4、mbedTLS、SQLite、TinyCC 和 Zstandard 的来源。内核 lwIP、引导器 posix-uefi、OS01 原生程序和基础运行库由主仓维护。

当前构建仍使用主仓的补丁、配置和 Make 目标。后续逐包迁入构建配方和补丁，发布流水线将二进制包和版本快照写入独立制品存储。不要提交上游源码树、构建目录、私钥或用户数据。
