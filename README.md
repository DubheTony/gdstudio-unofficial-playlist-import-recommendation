# GD Studio 非官方歌单导入与推荐工具

一组围绕 [GD音乐台](https://music.gdstudio.xyz/) 的本地工具：扫描本地曲库、匹配 GD 音乐源、用 Embeat 生成相似歌曲推荐，再把 JSON 歌单导入当前浏览器。

Embeat 推荐模型由 GD Studio 原项目作者开发。本仓库不自研或分发该模型，只调用 GD 音乐台页面当前使用的 Embeat 推荐请求，并提供曲库整理、匹配和本地歌单导入。原项目：[GD Studio/Embeat](https://github.com/gdstudio-org/Embeat)。

## 包含的工具

- **[gd-embeat-import.user.js](gd-embeat-import.user.js)**：把 GD Studio 匹配结果或 Embeat 推荐 JSON 导入浏览器本地歌单，可追加、逐首移出和导出备份。
- **`music_seeds.py`**：只读本地音频标签和文件名，生成曲库盘点与可编辑的推荐种子清单。必须显式指定音乐目录；不上传音频文件。
- **`match_gdstudio.py`**：将曲库元数据与 GD 音乐源搜索结果匹配，输出匹配明细和可导入歌单。
- **`build_gd_recommendations.py`**：按已匹配曲目查询 Embeat 相似歌曲，合并、去重并排除曲库已有歌曲，输出推荐候选。
- **`convert_netease_playlist.py`**：按候选顺序匹配网易云，用网易云曲目 ID 生成可导入的 JSON。

## 环境要求

- Python 3.10 或更高版本。
- 曲库扫描需要 `mutagen`；推荐结果构建需要 `zhconv`：

  ```bash
  python -m pip install mutagen zhconv
  ```

- 浏览器中打开 GD 音乐台，并使用支持 UserScript 的脚本管理器安装导入插件。
- 曲库在线匹配和 Embeat 候选采集通过本机 CDP 桥接服务访问 GD 页面。桥接地址为 `http://127.0.0.1:3456`，需要提供 `/eval?target=...`；仅在本机使用，不要暴露到公网。
- 网易云歌单转换直接使用 GD Studio 公开搜索 API，不需要 CDP 桥接。

## 推荐流程

### 1. 扫描并核对种子

```bash
python -I music_seeds.py scan --music-dir "<音乐目录>"
```

默认生成 `曲库扫描.json` 和 `种子清单.txt`。打开种子清单，删除不想用于推荐的歌曲，或修正歌名、歌手。曲库盘点文件会包含本机路径、文件名和音频标签；生成结果不要提交到仓库。

### 2. 匹配 GD 音乐源

先在浏览器打开 GD 音乐台，并从本机 CDP 桥接服务取得标签页 `target-id`，再运行：

```bash
python -I match_gdstudio.py --target-id "<target-id>" --inventory "曲库扫描.json" --interval 7
```

脚本会生成 `GDStudio匹配明细.csv` 和 `GDStudio歌单_*.json`。在匹配明细中复核标记为 `review` 的候选；输出文件已存在时脚本不会覆盖。

### 3. 获取 Embeat 推荐候选

```bash
python -I build_gd_recommendations.py fetch --target-id "<target-id>" --interval 7
python -I build_gd_recommendations.py build --limit 100
```

`fetch` 会复用 `_临时/gd-recommend/responses.jsonl` 中已有的查询结果。示例命令 `build --limit 100` 会生成最多 100 首候选，保存为 `推荐歌单_01.json`。

### 4. 生成网易云歌单

```bash
python -I convert_netease_playlist.py --input "推荐歌单_01.json" --output "推荐歌单_网易云.json"
```

脚本只查网易云，按推荐顺序写入确认匹配的曲目。同名同歌手有多个版本时，优先按 ISRC 或专辑区分；无法确认的曲目不写入。中断后重跑会复用已完成的搜索，已有输出不会覆盖。

### 5. 导入和管理本地歌单

从 [Releases](https://github.com/DubheTony/gdstudio-unofficial-playlist-import-recommendation/releases/latest) 下载 `gd-embeat-import.user.js`，在 UserScript 管理器中安装。刷新 GD 音乐台，点顶部「导入歌单」，选择 `推荐歌单_网易云.json`，核对预览后保存。

在导入的本地歌单里，手机端点歌曲右侧的「⋮」，桌面端打开歌曲的「更多」，再点「移出歌单」。10 秒内可撤销最近一次移出。当前这首歌和正在播放的队列不受影响；下次从这张歌单选歌时使用更新后的曲目。移出最后一首也会保留歌单。

本地歌单保存在当前浏览器的网站存储中，不会同步到 GD 账号；`music.gdstudio.xyz` 和 `music.gdstudio.org` 的存储互相独立。需要迁移时用插件的「备份」导出 JSON。

## API 使用条件与出处

GD Studio API 文档注明：API **仅供学习参考、禁止商用**；使用时需注明出处 **GD音乐台（music.gdstudio.xyz）**；请求频率上限为每 5 分钟 50 次，不要并行运行多个查询任务。API 文档约束的是接口调用，不代表获得音频、封面、歌词等主站资源的再分发授权；这些资源还需遵守主站自身的使用要求。

Embeat 推荐通过 GD 音乐台页面中的 `types=embeat_by_track` 请求获取。公开 API 文档没有单独列出这个请求参数，因此接口可能随站点调整而变化；本项目不代表 GD Studio 官方客户端。

- [GD Studio API 文档](https://music-api.ucds.me/api)
- [GD Studio 音乐台](https://music.gdstudio.xyz/)
- [Embeat 项目](https://github.com/gdstudio-org/Embeat)

匹配和推荐请求会向 GD Studio 发送歌曲名、歌手和曲目 ID 等元数据；不会上传本地音频文件。曲库盘点、匹配明细、推荐歌单和缓存可能包含个人曲目及本机文件信息，均为本地生成数据，不属于此仓库的发布文件。

## 代码许可

本仓库原创代码采用 [PolyForm Noncommercial 1.0.0](LICENSE)。该许可适用于本仓库的原创代码，不授予 GD Studio API、音乐、封面、歌词或其他第三方资源的权利；相关 API 和资源条件仍独立适用。

## 测试

```bash
python -I -B -m unittest discover -s . -p "test_gdstudio_matching.py" -v
python -I -B -m unittest discover -s . -p "test_music_seeds.py" -v
python -I -B -m unittest discover -s . -p "test_convert_netease_playlist.py" -v
node --check gd-embeat-import.user.js
node test_importer.js
```
