# nixos-servers 协作入口

默认简体中文。先查看 README.org、docs/decisions/0001-parallel-migration.org、Git 状态、暂存和未暂存差异。

- 仅维护 104-vps、oracle-vps、racknerd-vps、vps。保留硬件标识、stateVersion、授权边界和现有发布语义。
- 每次运行 `make check`。需要复核来源时按 README 运行 `make compare`。区分基线复现、候选求值、构建、激活及运行验收。
- 不使用跨仓库相对路径导入生产模块。不得把密码、密文、硬件转储、私有地址或原始日志写入版本库。
- 当前仅允许离线验证。勿启用 Webhook、生产写入、缓存上传、部署分支或远程操作。旧仓库不受本仓库控制。
- 创建工作树、提交、推送、PR、合并、部署与清理分别核对用户授权。治理、信任配置、基线和发布策略修改按 L5 人工审批。未知影响按全项目复核。
- 保持 Git 历史独立。交付应说明来源提交、验证结果、未验证项及恢复方式。
