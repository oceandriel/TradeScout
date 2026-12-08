# TradeScout — 轻量级外贸 B2B 客户搜索 Agent

TradeScout 是一个轻量、通用、可扩展的外贸 B2B 潜在客户搜索 Agent。用户通过 Web UI 自由输入目标行业与国家，Agent 自动通过搜索引擎发现潜在客户官网，提取联系人与公开邮箱，并结构化沉淀到本地 SQLite 客户库（支持筛选、编辑、星标与 CSV/JSON 导出）。

## 核心特性

- **极简轻量架构**：基于 Python 标准库（`http.server.ThreadingHTTPServer`、`sqlite3`、`concurrent.futures`）+ 仅 2 个轻量依赖（`requests`、`beautifulsoup4`），无需 Node.js 构建或重量级框架。
- **Serper 主搜索引擎 + 可扩展接口**：默认接入 [Serper](https://serper.dev/)（Google Search API），并通过抽象基类 `SearchProvider` 与 `SearchProviderRegistry` 解耦搜索后端，方便扩展其他搜索引擎。
- **UI 统一配置，告别 `.env`**：Serper API Key、LLM 模型配置（支持 OpenAI / DeepSeek / 通义千问 / Gemini / OpenRouter / Ollama / 自定义 OpenAI 兼容接口）及抓取参数均在网页「系统设置」页面中填写、测试和持久化保存。
- **专注客户资料沉淀**：保留邮箱字段与一键复制，不内置 Gmail 授权、SMTP 或群发邮件功能。
- **双环境友好**：支持 Windows 本地直接启动与测试，同时提供 Linux VPS + `systemd` 后台运行与持久化目录方案。
- **安全与 Git 隔离**：`data/` 目录、`*.db`、`*.key`、`.env` 已全部加入 `.gitignore`；API Key 不会返回给前端页面（仅展示脱敏掩码），在 Linux 下自动设置目录 `0700` 与数据库 `0600` 权限。

---

## 项目结构

```text
TradeScout/
├── run.py                      # 便捷启动入口
├── requirements.txt            # 轻量依赖 (requests, beautifulsoup4)
├── deploy/
│   ├── tradescout.service      # Linux systemd 后台服务单元模板
│   └── nginx.conf.example      # Nginx 反向代理配置示例
├── tradescout/
│   ├── config.py               # 运行时路径、默认设置、密钥脱敏
│   ├── database.py             # SQLite 持久化 (settings / search_tasks / leads)
│   ├── server.py               # 标准库多线程 HTTP 服务与 REST API
│   ├── search/
│   │   ├── base.py             # SearchProvider 抽象基类与数据模型
│   │   ├── registry.py         # SearchProviderRegistry 插件注册表
│   │   └── serper.py           # Serper (Google Search API) 实现
│   ├── llm/
│   │   └── client.py           # 通用 OpenAI 兼容 HTTP 客户端
│   ├── agent/
│   │   ├── crawler.py          # 轻量网页抓取与邮箱/Contact 页提取
│   │   └── scout.py            # TradeScoutAgent 任务编排器
│   └── web/                    # 单页 Web UI (index.html, styles.css, app.js)
└── tests/                      # 自动化单元与集成测试 (unittest)
```

---

## 1. Windows 本地启动与使用

### 1.1 安装依赖

建议使用虚拟环境（Python 3.10+）：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 1.2 启动服务

```powershell
python run.py
```

默认监听 `http://127.0.0.1:8080`，数据持久化在项目目录 `./data/tradescout.db`。

如需自定义端口或数据目录：

```powershell
python -m tradescout --host 127.0.0.1 --port 8080 --data-dir .\data
```

### 1.3 在 UI 中完成首次配置

1. 浏览器打开 `http://127.0.0.1:8080`。
2. 点击顶部 **「系统设置」**：
   - 填写 **Serper API Key**，点击 **「测试搜索连接」** 验证通过。
   - （可选）选择 LLM 服务商预设（如 OpenAI、DeepSeek、通义千问等），填写模型与 API Key，点击 **「测试 LLM 连接」**。若暂不配置 LLM，Agent 也会自动使用内置规则模式完成搜索与邮箱抽取。
   - 点击 **「保存全部设置」**。
3. 切换到 **「客户搜索」**，输入目标行业（如 `LED Lighting`）和目标国家（如 `Germany`），点击 **「开始搜索潜在客户」**。

---

## 2. 运行自动化测试

测试使用 Python 内置 `unittest` 并通过 Mock 隔离外部 HTTP 请求，无需真实 API Key 即可离线验证全部核心模块与 REST API：

```powershell
python -m unittest discover -s tests -v
```

---

## 3. Linux VPS 部署与 systemd 后台运行

以下以 Ubuntu / Debian 为例：

### 3.1 准备环境与代码

```bash
sudo apt update && sudo apt install -y python3 python3-venv git
sudo useradd --system --create-home --shell /bin/bash tradescout || true

sudo mkdir -p /opt/TradeScout /var/lib/tradescout
sudo chown -R tradescout:tradescout /opt/TradeScout /var/lib/tradescout

# 拉取代码到 /opt/TradeScout（或上传项目文件）
sudo -u tradescout git clone <你的仓库地址> /opt/TradeScout
cd /opt/TradeScout
sudo -u tradescout python3 -m venv .venv
sudo -u tradescout .venv/bin/pip install --upgrade pip
sudo -u tradescout .venv/bin/pip install -r requirements.txt
```

### 3.2 配置 systemd 守护进程

将服务模板复制到 `/etc/systemd/system/`：

```bash
sudo cp /opt/TradeScout/deploy/tradescout.service /etc/systemd/system/tradescout.service
sudo systemctl daemon-reload
sudo systemctl enable tradescout
sudo systemctl start tradescout
```

查看运行状态与日志：

```bash
sudo systemctl status tradescout
sudo journalctl -u tradescout -f
```

> **数据持久化说明**：`deploy/tradescout.service` 默认将 `TRADESCOUT_DATA_DIR` 设为 `/var/lib/tradescout`。SQLite 数据库与您在 UI 中保存的 API Key、LLM 配置均保存在 `/var/lib/tradescout/tradescout.db`，与 `/opt/TradeScout` 代码目录完全分离，更新代码或重启服务均不会丢失配置与客户数据。

### 3.3 公网访问安全建议

- 默认配置仅监听 `127.0.0.1:8080`。
- 如需公网访问，请勿直接裸露 `0.0.0.0:8080`，建议通过 SSH 端口转发：
  ```bash
  ssh -L 8080:127.0.0.1:8080 user@your-vps-ip
  ```
  或配合 `deploy/nginx.conf.example` 配置 **Nginx + HTTPS + Basic Auth** 认证后再对外开放。

---

## 4. 扩展新的搜索引擎

1. 在 `tradescout/search/` 下新建文件（例如 `tavily.py`），继承 `SearchProvider` 并实现 `search(request)` 与 `test_connection()`。
2. 在 `tradescout/search/registry.py` 的 `create_default_registry()` 中调用 `registry.register(YourNewProvider)`。
3. 前端「系统设置」页面的搜索引擎下拉列表会自动从 `/api/settings` 读取已注册的提供方。
