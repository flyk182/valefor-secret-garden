# 华利弗的秘密花园

《Crave Saga（华利弗 / 神绊的导师）》PC 端总启动器：管理 1P / 2P 客户端、小黑屋与对应脚本的检测、下载、校验和热更新。

## 目录说明

- `run_garden.py`：总启动器（Tkinter 界面，负责启动各组件与检查更新）。
- `garden_updater.py`：组件检测、下载、分卷合并、SHA-256 校验、解压安装与启动器自更新。
- `publish_github.py`：打包组件并发布到 GitHub Releases、更新线上清单。
- `启动华利弗的秘密花园.bat`：Windows 启动入口。
- `hot-update/manifest.json`：线上更新清单（由发布脚本自动更新）。
- `client_icon_1p*` / `client_icon_2p*` / `garden_icon_256.png` / `secret_garden.ico`：界面与窗口图标。

## 启动

双击 `启动华利弗的秘密花园.bat`，或在命令行运行：

```powershell
python run_garden.py
```

首次启动会从 GitHub 读取更新清单，按需下载缺失组件；组件与客户端体积较大，更新文件放在 Releases 附件中。

## 更新源

- 仓库：https://github.com/flyk182/valefor-secret-garden
- 清单：`hot-update/manifest.json`
- 分支：`main`

## 发布（仅在需要发布时执行）

```powershell
python publish_github.py build
python publish_github.py publish --notes "更新说明"
```

脚本读取 `%USERPROFILE%\.config\hlf_secret_garden\github_token.txt` 中的 GitHub 令牌，打包组件、上传分卷到 GitHub Releases，并更新 `hot-update/manifest.json`。
