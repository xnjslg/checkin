# 配置与入口

路径以本地项目根为基准；`--config` 指定文件中的相对路径按配置文件目录解析。先复制 `config.example.json` 为不入库的 `config.json`，所有任务初始关闭。

`sources` 配置固定来源的运行环境和目录。`tasks` 配置 `enabled`、`env_file`、`allow_actions` 与 `timeout`。所需凭据变量以 `catalog/` 对应任务的 `env`、`optional_env` 为准。凭据文件是 JSON 对象，权限应为 `0600`，目录为 `0700`。

```bash
python checkin.py list
python checkin.py plan miyoushe
python checkin.py prepare --install hub
```

`prepare` 将指定固定版本下载到 `.runtime/sources/`，复用同版本目录；安装依赖前检查配置的解释器。B 站与网易云等独立程序需要另外按来源准备，发布仓库不包含二进制或已安装副本。

测试不会进行真实登录或签到。部分上游接线测试需要先准备 `jd-litre`、`hrt-lcmovie`、`wps-sign`、`leaflow`、`didi-hudiemon`，缺少这些源码时会明确跳过；准备后再运行可验证固定模块接线。仅无依赖测试通过不能替代这些验证。

需要额外动作的平台必须显式配置 `allow_actions: true`；这个总开关不能替代对子功能的审阅。用户应明确选择上传、分享、邮件、关注、抽奖等行为及相关资源消耗。不要直接执行未审阅上游默认入口。

`python checkin.py run <任务ID>` 只运行指定平台，无参数 `run` 会运行全部已启用平台。进程退出、接口接受、任务完成与奖励到账分别判断。返回码 1 表示有失败、阻塞或未确认；2 表示配置、锁等入口错误。

本地配置和上游账号文件均不进入仓库；不要把凭据直接写进源码、命令行参数或公开故障报告。
