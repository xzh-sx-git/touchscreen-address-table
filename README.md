# 昆仑触摸屏地址表生成器

一个免费的 Windows 桌面工具，根据嵌入式项目中的 `DataDefine.h` 与现有 CSV 模板，检查并生成昆仑触摸屏 Modbus 地址表。

[下载最新版本](https://github.com/xzh-sx-git/touchscreen-address-table/releases/latest)

## 功能

- 扫描项目目录中的 `DataDefine.h`。
- 分析 `GUR`、`GUW`、`GUS` 用户区地址并检查冲突。
- 在现有 CSV 模板基础上补充缺失条目、修正地址。
- 支持只检测、不写入文件。
- 显示冲突、位域和类型不一致等诊断结果。
- 支持拖放项目目录和常用路径记忆。

详细说明见 [说明.md](说明.md)。

## 下载与使用

1. 打开 [最新 Release](https://github.com/xzh-sx-git/touchscreen-address-table/releases/latest)。
2. 下载名称以 `touchscreen-address-table-` 开头的 Windows EXE。
3. 选择项目目录及 CSV 模板后检查并生成。

程序无需登录、授权文件或联网。首次运行可能出现 Windows SmartScreen 提示，可核对 Release 中提供的 SHA-256。

## 从源码运行

需要 Windows 和 Python 3.9 及以上版本。

```powershell
python -m pip install -r requirements.txt
python export_modbus_gui.py
```

命令行入口：

```powershell
python export_modbus_csv.py <项目目录> --detect
```

## 构建 EXE

```powershell
python -m pip install -r requirements-build.txt
python build_exe.py
```

输出位于 `dist/`，该目录不会提交到 Git。

## 开源与隐私

- 本项目采用 [Apache License 2.0](LICENSE)。
- 所有分析都在本机完成。
- 程序不包含授权锁、账号、广告、遥测或网络请求。

## 参与贡献

请使用脱敏的 `DataDefine.h` 和模板复现问题，不要在 issue 中上传客户项目、真实地址表或私钥。
