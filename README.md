# checkin

通过 Python 统一管理固定版本的签到脚本和本地适配器，提供任务列表、预检、单项执行、奖励回查与定时调度。任务目录包含多个社区、云盘和会员平台；接口可用性与奖励规则由各平台决定。

本仓库是经过隐私整理的发布版本，不包含任何账号、Cookie、令牌、运行记录、机器配置或下载的上游源码。所有任务默认关闭，定时名单是示例，不会随下载自动执行。

## 快速开始

使用独立 Python 环境。示例使用 Conda：

```bash
conda create -n checkin python=3.12
conda activate checkin
python -m pip install requests playwright
cp config.example.json config.json
python checkin.py list
python checkin.py plan miyoushe
python scripts/test.py
```

按实际环境修改 `sources` 中的 Python 和可执行文件路径。部分来源需要 Node.js；浏览器任务还需安装 Playwright Chromium。按需准备指定来源：

```bash
python checkin.py prepare --install hub
```

凭据保存在 `secrets/`，先检查脚本动作和凭据类型，再开启单个平台。`plan` 只做预检，不验证会话或奖励。运行命令会真实签到、做任务或领奖，应在明确配置后使用：

```bash
python checkin.py run miyoushe
```

## 文档

| 文档 | 内容 |
| --- | --- |
| [配置](docs/configuration.md) | CLI、配置与来源准备 |
| [平台接入](docs/platforms.md) | 凭据类型与功能限制 |
| [调度与运维](docs/operations.md) | 定时样例、去重、未知结果恢复 |
| [排障经验](docs/troubleshooting.md) | 失败类型、处理方法和验证边界 |
| [来源与发布范围](docs/provenance.md) | 上游归属、版本和隐私范围 |
| [Agent 约束](AGENTS.md) | 目录、开发、验证及发布要求 |

第三方来源按 `catalog/` 中固定提交获取，其许可证与使用条件分别适用。本次上传未为整个项目新增统一许可证；未附许可证不等于第三方内容没有使用限制。
