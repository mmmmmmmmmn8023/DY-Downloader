# Third-party notice

本目录中的以下文件来自 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API)（`main` 分支，2026-12-22 获取）：

- `sm3.py`
- `abogus.py`（唯一修改：将 `from dtk.signing.native.sm3 import sm3_to_array` 改为相对导入 `from .sm3 import sm3_to_array`）
- `websign.py`

原作者：Evil0ctal 及 Douyin_TikTok_Download_API 贡献者
许可证：Apache License 2.0，副本见同目录 `LICENSE`

`signer.py` 是 DYD 项目按上述公开签名实现编写的适配层（请求参数、Cookie UIFID 提取、HTTP 发送与响应解析），不包含 TikTokDownloader（GPL-3.0）的代码。

原始签名实现参考：

- A-Bogus：逆向自抖音 `bdms.js` v1.0.1.19-fix.01
- WebSign：逆向自抖音 secsdk（`runtime_bundler_34.js`, `@byted/secsdk-strategy` v1.0.40, project-id `douyin_web`）
