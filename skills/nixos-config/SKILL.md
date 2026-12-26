---
name: nixos-config
description: 核对本项目 NixOS 主机配置与影响范围。
---

本仓库为迁移候选。保留主机身份、stateVersion 和锁定版本。使用 make inspect、make impact 和 make verify HOST=<主机>，再预览 make cost HOST=<主机>。不得执行激活、远程写入、切换、重启或上传闭包。

参见 [ADR 0002](../../docs/decisions/0002-local-candidates.org)。
