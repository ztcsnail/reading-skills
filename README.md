# reading-skills · 个人读书工作流 Agent Skills

一套把 **「找书下书 → 微信读书看笔记 → 读书会整理输出」** 串成闭环的 3 个 Agent Skills（均已通过 NLPM 100/100 质量评分）。

```text
找书/批量下载 (zld) ──▶ 一键导入微信读书 (zlib weread)
                              │
                              ▼
                  查书架/统计/导出划线笔记 (weread-skills)
                              │
                              ▼
               读书会事实核查 + 公众号精排输出 (wechat-bookclub-editor)
```

---

## 一、包含的 3 个 Skill

| Skill | 路径 | 解决什么问题 | 典型用法 |
|---|---|---|---|
| **`zld`** | `skills/zld` | Z-Library 批量搜书、下载原生电子书、分类归档并推送微信读书 | “帮我找《稀缺》中英文两版，下载到 Books 分类并推到微信读书” |
| **`weread-skills`** | `skills/weread-skills` | 微信读书官方助手：查书架、年度/月度阅读统计、导出划线和想法、查书评与推荐 | “今年我读了几本书、读了多久？” / “导出我在《穷查理宝典》里的划线” |
| **`wechat-bookclub-editor`** | `skills/wechat-bookclub-editor` | 把读书会音频、逐字稿或笔记加工为经事实核查的公众号文章、逻辑审计和精排 HTML（按需生成 Learning Map PDF） | “把昨晚《穷查理宝典》读书会逐字稿整理成公众号文章并核查观点” |

---

## 二、怎么安装与配置（从零跑通）

### 1. 安装 Skill 到本地 Agent
将 `skills/` 下的目录复制到你的 Agent Skills 目录（例如 `~/.agents/skills/` 或 `~/.gemini/antigravity-cli/skills/`），或使用：
```bash
npx skills add ztcsnail/reading-skills -g -y
```

### 2. 配置 `zld`（Z-Library 下载 + 推送微信读书）
1. **安装最新版 `zlib-cli`（macOS / Homebrew）**：
   ```bash
   brew tap heartleo/tap
   brew install heartleo/tap/zlib-cli
   ```
2. **填写 Z-Library 账号与代理**（`~/.config/zlib/.env`）：
   ```env
   ZLIB_PROXY=http://127.0.0.1:7897
   EMAIL=你的Z-Library邮箱
   PASSWORD=你的Z-Library密码
   ```
3. **检查环境与额度**：
   让 Agent 运行 `zld doctor`，确认 `zlib CLI / credentials / domain / session` 全部为 `ok`。
4. **（可选）扫码登录微信读书，开启一键推书**：
   ```bash
   zlib weread login
   ```
   登录一次后，下载完电子书即可通过 `zlib weread import --json "<文件路径>"` 直接导入微信读书书架。

### 3. 配置 `weread-skills`（微信读书官方助手）
1. 浏览器登录微信读书网页版，打开官方页面获取专属 API Key（`wrk-` 开头）：
   - [https://weread.qq.com/r/weread-skills](https://weread.qq.com/r/weread-skills)
2. 写入环境变量（`~/.zshrc`）：
   ```bash
   echo 'export WEREAD_API_KEY="wrk-你的Key"' >> ~/.zshrc && source ~/.zshrc
   ```

### 4. 配置 `wechat-bookclub-editor`（读书会编辑）
- 直接提供读书会的 Markdown / TXT / SRT 逐字稿或音频文件即可使用；
- 若仅需公众号文章与逻辑审计，默认不生成 PDF；需要打印版或学习地图时，在指令中明确说明“生成 Learning Map PDF”。

---

## 三、日常怎么用（直接对 Agent 说话）

- **找书 & 推书**：
  > “帮我找《稀缺》，下载中英文两版，按 `书名 - 作者` 放到我的 `Books` 对应分类，并推送到微信读书。”
- **看阅读统计**：
  > “今年我读了几本书？读了多久？统计一下。”
- **导出划线做素材**：
  > “导出我在微信读书里《穷查理宝典》的全部划线和想法。”
- **读书会成稿**：
  > “这是昨晚读书会的逐字稿，帮我整理成公众号文章，并单独列一份逻辑与事实核查建议。”

---

## 四、常见问题

- **克隆 GitHub 或 `npx skills` 报 `SSL_ERROR_SYSCALL`**：
  本地代理未透传给 `git` 时，可临时指定代理：
  ```bash
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.proxy GIT_CONFIG_VALUE_0=http://127.0.0.1:7897 npx skills add ztcsnail/reading-skills -g -y
  ```
- **安全说明**：
  本仓库不含任何个人 API Key、账号密码或 Cookie；所有凭据均仅保存在使用者本机环境变量或 `~/.config/zlib/.env` 中。
