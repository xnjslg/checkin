# 定时与运维

`deploy/schedule.json` 是演示名单，`config.json` 中任务默认关闭。只将已在自己的账号完成官方核验的平台加入定时；名单与任务开关必须同时满足。

```bash
python scripts/scheduled_run.py --plan
python scripts/test.py
```

`deploy/systemd/` 提供用户级单元样例：路径使用用户目录下的 `projects/checkin` 和 Conda 环境，仅是可修改的安装约定。先按自己的目录、解释器和网络修改，再安装到 `~/.config/systemd/user/` 并用 `systemctl --user` 加载。样例每日北京时间 09:30 触发，不包含个人平台选择和通知设置。检查下次触发时间，机器关机或 WSL 退出期间不能保证执行。

执行器串行运行，使用项目运行锁、单项超时、日级去重和跨日未知结果保护。`Persistent=true` 可补触发错过的一轮，不补历史每天奖励。没有自动失败重试或短信交互。

最近报告索引为 `.runtime/scheduler/latest.json`，摘要在 `.runtime/reports/scheduled/`，私有日志在 `.runtime/logs/scheduled/`。平台自己的报告与动作检查点独立存在。日志和报告可能包含个人信息，不应提交或整目录分享。

当天已尝试会被跳过；`already_attempted` 不表示业务成功，应查前次结果。进程中断或未知请求保留 `needs_review`，先查询官方任务、余额和流水，再保存脱敏证据并解除指定检查点：

```bash
python scripts/scheduled_run.py --resolve '<任务ID>' --day '<YYYY-MM-DD>' --reason '<核验结论与本地证据路径>'
```

解除只标记调度状态，不执行业务，也不清除平台检查点。不要删除状态目录强制重跑。补做另存报告，不改写历史运行结果。

变更代码后运行离线测试和受影响任务预检。更改 systemd 源文件后重新安装并 daemon-reload；已启用、真实执行、奖励到账分别验证。网络问题先只读诊断，修改网络或重启服务应有明确授权。
