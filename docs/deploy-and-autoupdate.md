# 服务端部署与客户端自动热更新指南

本工程采用商业级 **“壳肉分离（轻量客户端极速壳 + 自有云服务器 Nginx 按需初始化 Python 底座 + 秒级差分热更新）”** 生产架构：
- **安装包轻巧极速（~75 MB）**：主程序 `setup.exe` 仅包含 Electron 工作台界面及我们自研的 `runtime/`、`packages/doc_engine/`、`skills/` 轻量源码（不再捆绑 1.46 万个零散第三方 Python 文件），**点击“重启升级”从过去 5 分钟骤降至 `3 ~ 5 秒` 瞬间完成**！
- **零环境依赖（纯净客户电脑开箱即用）**：客户电脑**无需预装任何 Python**。首次打开软件时，客户端自动从你的 Nginx 更新目录流式下载一次 `python-runtime-win32-x64-v1.tar.gz`，高速解压至独立缓存区 `%LOCALAPPDATA%\mayi-agent-plus\python-runtime\v1\` 并永久复用——**后续无论升级多少个版本，均无需再次下载或重装 Python 底座**！
- **零服务器算力成本**：几百 MB 的招标 PDF/Excel 解析与 Word 真实排版测页均在用户本机完成，商业标书不外传；云服务器仅需一个几 MB 内存的 Nginx 静态目录托管更新包。
- **`blockmap` 极速差分升级**：当你修改前端界面、升级青天质检规则或更新 Python 脚本并发出新版本后，已安装的客户端会自动对比 `.blockmap` 块哈希，**通过 HTTP Range 请求在后台仅下载变动的几 MB 数据块**，下载完毕后在左下角提示一键重启生效（或关闭软件时静默完成覆盖升级）。

---

## 一、全链路自动更新原理

```mermaid
sequenceDiagram
    participant Dev as 开发者本机
    participant Srv as 云服务器 Nginx (/var/www/mayi-updates/)
    participant App as 用户桌面客户端 (蚂蚁 Agent Plus)

    Dev->>Dev: node scripts/publish-release.mjs --bump patch
    Note over Dev: 1. 组装便携 Python (build-python/)<br/>2. 生成 setup-0.1.1.exe + .blockmap + latest.yml
    Dev->>Srv: 先上传 .exe 与 .blockmap，最后覆盖 latest.yml
    App->>Srv: 启动后 6s 及每 30 分钟轮询 GET latest.yml (禁缓存)
    Srv-->>App: 返回最新版本 0.1.1 及 sha512 指纹
    App->>Srv: 对比本地旧包与新 .blockmap，HTTP Range 增量拉取差异块
    Note over App: 左下角实时显示蓝色下载进度条 (0% -> 100%)
    App->>App: 点击“🚀 升级至 v0.1.1（点击重启）”静默替换并拉起新版
```

---

## 二、第 1 步：在你的 Linux 云服务器配置 Nginx（仅首次做一次）

1. 登录你的云服务器，创建用于存放安装包与热更索引的静态目录：
   ```bash
   sudo mkdir -p /var/www/mayi-updates
   sudo chown -R root:root /var/www/mayi-updates
   sudo chmod -R 755 /var/www/mayi-updates
   ```
2. 将项目中的 [deploy/nginx-mayi-updates.conf](file:///D:/project-test/mayi-agent-plus/deploy/nginx-mayi-updates.conf) 合入你的 Nginx 站点配置（若使用**宝塔面板**，直接在对应网站的“配置文件”中添加其中的 `location /mayi-updates/ { ... }` 代码块即可）。
   > [!IMPORTANT]
   > 务必保留模板中对 `\.yml$` 的 `Cache-Control: no-store, no-cache` 配置！如果 `latest.yml` 被 Nginx 或 CDN 缓存，客户端将无法及时感知你刚发布的新版本。
3. 重载 Nginx 配置使其生效：
   ```bash
   sudo nginx -t && sudo nginx -s reload
   ```
   此时你的热更新源地址即为：`https://你的域名或公网IP/mayi-updates/`。

---

## 三、第 2 步：首次发布（上传独立 Python 底座包 + 首发轻量客户端）

1. **构建并上传独立 Python 底座包（仅首次或修改 `requirements.txt` 时执行一次！）**：
   ```powershell
   node scripts/build-python-runtime-pack.mjs --scp ubuntu@124.221.239.20:/var/www/html/mayi-updates
   ```
2. **打包并发布轻量客户端安装包（或首次加 `--with-runtime` 一条命令同时发两个包）**：
   ```powershell
   node scripts/publish-release.mjs --version 0.2.0 --url http://124.221.239.20:8090/mayi-updates/ --scp ubuntu@124.221.239.20:/var/www/html/mayi-updates
   ```

---

## 四、第 3 步：后续日常更新发版（秒级打包、秒级重启热更！）

后续无论你修改了 Vue 界面、`runtime/*.py`、`packages/doc_engine/*.py` 还是升级了 `skills/document-authoring` 青天质检规则，**完全不需要重打 Python 底座包**，只需执行一行命令：

```powershell
# 自动把版本号 +1，15 秒打出轻量安装包并原子上传至服务器
pnpm release:patch
# 等价于：node scripts/publish-release.mjs --bump patch --scp ubuntu@124.221.239.20:/var/www/html/mayi-updates
```

### 客户端侧的用户体验
1. **自动监听**：用户打开软件 6 秒后自动检查一次，运行期间每 **30 分钟**在后台静默检查一次（也可在左下角 **“⚙️ 设置”** 中点击“检查更新”，或动态修改测试服务器 URL）。
2. **无感后台差分下载**：监听到服务器 `latest.yml` 版本号高于本机版本时，无需弹窗打扰，直接在左下角显示蓝色进度条后台增量拉取差异块（若仅改了业务代码/Skill，通常只需下载几 MB）。
3. **任务保护与静默安装**：下载达 100% 后，左下角变为绿色按钮 **“🚀 升级至 v0.1.1（点击重启）”**：
   - 若当前有标书任务正在运行，点击时会先弹窗保护确认，避免误断任务；
   - 即使用户不点重启按钮，当用户正常关闭软件退出时（`autoInstallOnAppQuit = true`），也会自动静默完成升级，下次打开即为新版本。
