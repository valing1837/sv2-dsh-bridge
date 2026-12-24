# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| 1.0.x | ✅ |
| < 1.0 | ❌ |

## Reporting a Vulnerability

**请不要在公开 issue 中披露安全漏洞。**

请通过 GitHub 的私密漏洞报告功能提交：[Report a vulnerability](https://github.com/valing1837/sv2-dsh-bridge/security/advisories/new)。我们会尽快确认并回复；修复后会在 release notes 中致谢（如你愿意）。

## 范围与注意事项

- 本项目的桥脚本运行在用户本机的 Synthesizer V Studio 2 进程内，通过本地文件通道与 DSH 侧通信；它**没有网络服务、也不应监听端口**。
- 桥能改写工程内容。默认写操作是 dry-run 或有备份的；请只在自己拥有/已备份的工程上使用。
- 不要在 issue、PR、日志或示例中提交：访问令牌、`.dsh/.credentials.yaml`、个人工程/音频文件（除非你有权公开且确有必要）。
- 依赖漏洞请同时参考 [Dependabot alerts](https://github.com/valing1837/sv2-dsh-bridge/security) 与各依赖的公告。
