# LensPilot

开源免费的摄影师一站式工作流桌面软件：拷卡 → AI 选片 → 照片编辑与预设 → 批量导出 → 云端交付（可选）。

> 代码以 **GPL-3.0-or-later** 开源；AI 模型权重以 **CC-BY-NC 4.0** 向非商业用途开放（商业授权另行提供）。

## 功能

| 模块 | 说明 |
|---|---|
| 💾 **自动拷卡** | 检测 SD 卡 / 移动存储 → 去重拷贝 → MD5 校验 → 多卡排队；FTP 相机传输；文件夹监听（联机拍摄） |
| 🤖 **AI 选片** | 美学评分 + 模糊检测 + 眼部状态 + 去重特征；Score-CAM / Grad-CAM 热力图；ONNX CPU / PyTorch GPU 双后端 |
| 🎨 **照片编辑与预设** | 非破坏调色/裁剪/蒙版/污点/版本；预设卡片墙、批量套用、自适应 look transfer、XMP 导入导出 |
| 🗂 **目录资产管理**（0.10.0） | 导入文件夹建目录库、文件夹树/收藏夹/智能收藏/关键词、个人星级/色标/旗标、搜索筛选、XMP 双向同步 |
| 🖨 **批量导出** | 多格式批量导出，可选文字/图片水印 |
| ⚡ **自动化** | 拷卡→选片→导出/上传 流水线 + 定时任务 |
| ✨ **AI 助手** | 本地/自备大模型 Agent，100+ 工具操作照片、写报告、知识库检索、定时与热文件夹触发 |
| ☁ **云端交付**（可选） | 登录云账号后：备份、在线浏览、客户相册交付。不登录不影响任何本地功能 |

所有功能**免费且无使用限制**：登录仅用于可选的云端服务。

## 仓库结构

```
├── electron_app/      # Electron 桌面应用（主程序）
│   ├── main.js / preload.js / src/     # Electron + 原生 JS 前端
│   ├── python_backend/                 # Python 后端（IPC 子进程，AI 评分/修图/Agent）
│   └── build-*.sh / build-win-*.bat    # Win / macOS / Linux 构建脚本
├── scripts/           # gphoto2（联机拍摄）构建脚本、LUT 生成、i18n 工具
├── smoke_test/        # 冒烟 / 回归测试（脱离 Electron 直连 Python 后端）
└── docs/              # 架构文档（命令注册表、硬件指南）
```

## 快速开始

### 开发运行

```bash
cd electron_app
npm install

# Python 依赖（二选一）：
pip install -r python_backend/requirements_onnx.txt   # CPU/ONNX 版（~60MB）
pip install -r python_backend/requirements_cuda.txt   # GPU/PyTorch 版（~930MB）

npm start
```

AI 模型权重在首次使用对应功能时自动下载，无需手动放置。

### 打包

```bash
cd electron_app
./build-win-cpu.bat      # Windows CPU 版安装程序
./build-win-gpu.bat      # Windows GPU 版安装程序
./build-mac.sh cpu       # macOS CPU 版（gpu 为 MPS 版）
./build-cpu.sh           # Linux CPU 版
```

## 模型权重许可（重要）

本软件运行所需的 AI 模型权重文件**不适用 GPL-3.0**，采用 CC-BY-NC 4.0 双许可：

- **非商业用途**（个人学习/研究/个人照片处理）：免费，自动下载即可使用
- **商业用途**（职业交付、企业内部使用、产品集成、再分发）：需联系作者取得授权

权重许可全文：[electron_app/python_backend/photo_s_plugin_auto_tone/LICENSE-WEIGHTS.txt](electron_app/python_backend/photo_s_plugin_auto_tone/LICENSE-WEIGHTS.txt)

## 文档

- [应用架构与构建说明](electron_app/README.md)
- [命令注册表（IPC/UI/Agent 共享命令）](docs/COMMAND_REGISTRY.md)
- [硬件兼容指南](docs/hardware-guide.zh.md)
- [联机拍摄（gphoto2）Windows 构建说明](scripts/gphoto2_windows_setup.md)

## 测试

```bash
python smoke_test/smoke_test.py                 # 全功能冒烟测试（无需 API key）
python smoke_test/smoke_test.py --modules scoring   # 只跑指定模块
python smoke_test/test_batch_export.py          # 批量导出回归
python smoke_test/test_editor_presets.py        # 预设 CRUD / edits 清洗
python smoke_test/test_grade_edits.py           # HSL/分级/暗角/颗粒 生效链路
python smoke_test/test_digital_employee.py      # 数字员工管线（脱离 Electron）
python smoke_test/test_command_consistency.py   # 前端命令 ⊆ IPC 白名单 ⊆ 后端注册
python smoke_test/test_backend_resilience.py    # 跨设备健壮性：无 USERNAME 兜底 / GPU→CPU 回退 / 加载失败分类 / 中文路径 / 下载截断 / 旧版评分缓存失效
python smoke_test/test_heatmap_onnx.py          # CPU 版热力图：特征图输出按 名字/形状 查找 + Score-CAM 真实出图
python smoke_test/test_raw_develop.py           # RAW 原生解码：开发域数学 / orientation 表 / 缓存失效 / develop 接管（LP_RAW_SAMPLE=文件 跑真机冒烟）
python smoke_test/test_p4_optics.py             # 镜头校正：畸变自动构图无黑边 / 暗角中点 / 色差 R-B 独立 / 旧 ca 兼容
python smoke_test/test_catalog.py               # DAM 目录：导入/增量/离线/重连 / XMP 合并写回 / 收藏 / 搜索
python smoke_test/test_p4_combine.py            # 蒙版组件 add/sub/inter + 笔刷加减组合
python smoke_test/test_v092_mask_preview.py     # 蒙版范围叠加与裁剪/旋转/镜头同坐标（混合组件可出图）
node smoke_test/test_python_service.js          # Electron↔Python 进程管理：环境变量白名单 / 中文往返 / 重启（不需要 Electron）
python smoke_test/test_update_channel.py         # 应用内更新链路静态一致性：下载器白名单 / 页面不走 base64 / 主进程模块进打包清单 / 两条 CSP
electron_app/node_modules/electron/dist/electron.exe smoke_test/test_update_download.js   # 更新包的主进程下载器：跳转 / 截断 / 校验不符 / 超时 / 并发 / >402MB 大文件
electron_app/node_modules/electron/dist/electron.exe smoke_test/test_renderer.js   # 渲染层接线：后端掉线提示与自动重载 / 校准页 RAW 显示 / 应用内更新（IPC 全打桩）
node smoke_test/_check_i18n_keys.js             # i18n key 三语齐（electron_app/ 下运行）
```

GPU 版打包会裁剪 CUDA DLL 以缩小安装包。裁剪的正确性标准是**显卡推理结果与 CPU 一致**，
而不是「能跑不报错」——后者曾放行过一套把评分算错的引擎库。`build-win-gpu.bat` 在裁剪后
自动执行数值对账；改动 `electron_app/trim-cuda-dlls.py` 的清单后必须手动重跑：

```bash
cd electron_app
python test-dll-trim.py            # 逐个 DLL + 整份清单，GPU vs CPU 四种推理形态对账
python test-dll-trim.py --quick    # 只测将随包发布的清单（需 NVIDIA 显卡）
```

`smoke_test/` 下每个 `test_*.py` 都是独立可运行的集成测试（文件头部有覆盖范围说明），
测试直接 import `python_backend/` 模块并通过 stdin/stdout IPC 与后端交互，不需要 Electron。
依赖安装见上文「从源码构建」。

## 协议

- 代码：[GPL-3.0-or-later](LICENSE)
- 模型权重：CC-BY-NC 4.0（见上文）
- 第三方组件：[electron_app/THIRD_PARTY_LICENSES.txt](electron_app/THIRD_PARTY_LICENSES.txt)

## 作者

© 2026 Dongwu259 (Dongwu259) — [dwphoto.top](https://dwphoto.top)
