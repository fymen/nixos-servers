---
name: network-maintenance
description: 排查家庭出口、Honk、Doona、Tailscale、SSH 隧道和中继服务的归属及变更影响。
---

# 网络维护

1. 用 `make inspect` 确定主机。查系统服务、接口、监听地址、主机防火墙和用户隧道，区分本机、tailnet、家庭网络及远程服务。
2. 先看 [网络决策](../../docs/decisions/0003-network-routing.org)。Honk 实时策略由 Doona 持有。检查 direct(must) 豁免顺序、占位符和 DNS 监听，禁止把节点、令牌或完整运行配置写入仓库。
3. 修改自动回退时覆盖不可达、命令异常、手动改选、重启与恢复。修改监控时覆盖缺测、进程重启和跨日。使用模拟 CLI、本地样本与内存数据库。
4. 先运行 `make unit` 和受影响主机的 verify。需要实时读写时核对 [Honk 说明](../../Readme.org) 或 [中继账号说明](../../docs/relay-users.org)。导出、恢复、密钥轮换与部署各有独立影响。
