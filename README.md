# Firetest

Firetest 现在采用标准化分层结构，业务代码全部收敛到 `firetest/` 包内，根目录只保留项目配置、文档、脚本和测试目录。

## 目录结构

- `firetest/cli/`: 命令行入口
- `firetest/scheduler/`: 调度与自动补量逻辑
- `firetest/orchestration/`: producer / consumer / supervisor 编排链路
- `firetest/runtime/`: 注册引擎、邮箱服务、OAuth 与批处理运行时
- `firetest/legacy/`: 旧注册主流程与兼容逻辑
- `firetest/auth/`: 协议注册与 token 相关实现
- `firetest/browser/`: Playwright sentinel 浏览器辅助能力
- `firetest/providers/`: Duck、Firefox Relay、别名与 IMAP 读取 provider
- `firetest/storage/`: Email 队列、Duck 状态与持久化存储
- `firetest/support/`: 控制台与公共支撑能力
- `scripts/`: live batch / smoke / 诊断入口脚本
- `tests/`: 全量单测与 workflow 校验
- `.github/workflows/`: CI 与线上批处理工作流

## 常用入口

- `firetest-register`
- `firetest-register-legacy`
- `firetest-scheduler`
- `firetest-supervisor`
- `firetest-producer`
- `firetest-consumer`

## 流程文档

- docs/live-batch-alias-super-doc.md: live-batch-alias 工作流与脚本的完整链路说明

- docs/live-batch-alias-config-guide.md: live-batch-alias 参数、TAG_EMAIL_LIST、Zoho 收件箱与 alias 修改指南

## 运行方式

```bash
uv sync
uv run python -m unittest discover -s tests -p "test_*.py" -v
```
