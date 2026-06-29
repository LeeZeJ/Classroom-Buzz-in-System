# 课堂抢答系统

一个单机部署的课堂抢答 Web 应用，支持局域网访问、抢答模式、连点模式、题库加载、管理员评判、计分榜和重复登录保护。

## 功能

- 学生使用学号和本次课堂密码登录。
- 管理员可切换抢答模式/连点模式、加载题库、发起或取消轮次、评判答案、清空数据。
- 抢答模式按客户端看到绿灯后的反应时间排序；红灯提前点击会取消本轮资格。
- 连点模式按限定时间内点击次数排序。
- 支持选择题和填空题，第一名可选择答题形式。
- 所有状态保存在当前 Python 进程内，重启后自动清空。

## 目录结构

```text
server.py                 Flask + Flask-SocketIO 后端
templates/index.html      单页前端
static/socket.io.min.js   本地 Socket.IO 客户端
students.json             示例账号名单
session 1.txt             示例题库 1
session 2.txt             示例题库 2
session 3.txt             示例题库 3
tests/                    回归测试
requirements.txt          Python 依赖
```

## 安装与运行

建议使用 Python 3.10 或更新版本。

```powershell
cd D:\WA\workspace\课堂抢答系统
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python server.py
```

默认端口为 `5000`。启动后终端会显示本机地址和局域网地址。

如需改端口：

```powershell
$env:PORT = "5001"
python server.py
```

## 配置

本发行版已移除真实学生名单、真实管理员信息和硬编码密钥。发布或上课前请按实际情况修改：

- `students.json`：账号名单，格式为 `[{"id": "A001", "name": "管理员"}]`。
- `ADMIN_ID`：管理员账号，默认是 `A001`，可用环境变量覆盖。
- `SECRET_KEY`：Flask 密钥。未设置时程序会在每次启动时生成临时密钥。
- `session 1.txt`、`session 2.txt`、`session 3.txt`：题库文件，可直接替换内容。

示例：

```powershell
$env:ADMIN_ID = "T001"
$env:SECRET_KEY = "replace-with-a-random-long-secret"
python server.py
```

## 题库格式

题目之间使用单独一行 `---` 分隔。选择题示例：

```markdown
### 1. 题干

* A. 选项 A
* B. 选项 B
* C. 选项 C
* D. 选项 D

> 提示内容
* **正确答案：** B
```

填空题示例：

```markdown
### 2. 填空题题干

> 提示内容
* **答案：** JavaScript
```

## 验证

```powershell
python -m py_compile server.py
python -m unittest tests.test_manual_judge
```

## 发行说明

- 不包含原工作区的安装包、运行日志、会话记录、待办文件或真实名单。
- `students.json` 和题库均为示例数据，请按课堂实际内容替换。
- 应用面向可信局域网课堂场景，不包含持久化数据库或正式身份认证系统。