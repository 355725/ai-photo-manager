# Excire Foto 4.1.6 拆解笔记（学习研究用）

> 目标：理解专业 AI 选片工具的**选片方法论与数据建模**，用于改进「AI 摄影管家」的选片架构。
> 方法：仅读取安装包内的静态文件（SQLite 模板库、前端 bundle 的 i18n 常量与常量定义），未运行程序、未绕过授权、未复制任何代码。
> 用途：个人学习研究，不传播。实现时独立编码，不参考其源码。

## 1. 技术栈

- Electron 应用（主进程 `electron-main.js` 212K + Angular 前端 bundle）
- 双 SQLite 库：`excire_foto.global.template.db`（全局：预设、设置）、`excire_foto.local.template.db`（本地：照片元数据、集合）
- 本地模型资源约 1G（node_modules / en-US / de 内）

## 2. 数据模型（关键表）

| 表 | 用途 |
|---|---|
| `photo_info` | 照片主表：`Stars` 星级、`FlagName` 标记、`ColorLabel` 色标、`SpecialTreatment`、`Ignored` |
| `metadata` | EXIF 全量：宽高、拍摄时间、时区、相机、镜头、快门、焦距、ISO、光圈 |
| `culling_collection` / `culling_cluster` | 选片集合与**聚类**（相似照片分组），簇带封面 `CoverId` |
| `duplicate` | 重复照片：`ClusterId` + `Origin`（标记哪张是原始） |
| `custom_collection_stack` | 堆栈（连拍/组照折叠），带封面与折叠状态 |
| `culling_profile` | **选片预设**，核心字段 `ProfileData`（JSON 配置） |
| `registered_collection` | 文件夹注册：`Recursive`、`AlwaysCreatePreviews`、`Status`、`Imported` |
| `persistent_result_collection` | 搜索/筛选结果持久化：`ImageResults`、`ResultsRegionIds` |
| `error_image` | 导入失败记录：`ErrorCode` |

设计要点：**「星级/色标/标记」是用户侧标注，「聚类 + 拒绝标记」是算法侧产出，两者分离。**

## 3. 选片流程（三阶段，非全局排序）

```
① 硬过滤（拒绝废片） → ② 相似分组（聚类） → ③ 组内相对比较，每组留 N 张
```

- **① 硬过滤**（不看分，只判是否触雷）：`rejectBlurry`（模糊）、`rejectOverOrUnderexposed`（过曝/欠曝）、`rejectClosedEyes`（闭眼）
- **② 分组**（可多选，按题材组合）：
  - `groupByPeople`：人脸聚类，距离阈值 **0.35**
  - `groupByScenes`：语义或颜色相似度，阈值 **0.25**（`semantic` / `color` 两种）
  - `groupByTime`：时间间隔 **6 秒**（婚礼）／**4 秒**（度假）
  - `groupByMoments`：连拍判定，阈值 **2 秒**（度假 1 秒）
  - `groupByContent`：关键词命中（按题材给不同词表）
- **③ 组内选**：`autoCullingPhotosKept` 每组保留 **2 张**；推荐依据 `autoCullingRecommendationAnnotations` 默认 `['face_sharpness']`

## 4. 评分/推荐用的是**客观指标**，不是模型自由打分

前端常量（`ASSOCIATIVE_INDEX_*`）暴露了可选依据：

- `sharpness`（整体清晰度）
- `face_sharpness` / `overall_face_sharpness`（人脸清晰度／全部人脸）
- `eye_sharpness` / `overall_eye_sharpness`（眼睛清晰度）
- `Aesthetics`（美学，唯一偏主观项）

→ **排序依据是本地可计算的客观量**（清晰度类可用 OpenCV 拉普拉斯方差算出），模型只承担识别（人脸、内容标签、语义向量），不承担"这张好不好看"的绝对评分。

## 5. 场景化预设（同一套引擎，不同参数）

内置 5 套：Default / AutoReject / People / Wedding / Vacation。差异在**分组开关 + 关键词表**：

- People：人物词表（male/female/portrait/solo/duo/crowd…）
- Wedding：婚礼词表（bridal_couple/cake/church/rose/fireworks…）
- Vacation：旅行词表（beach/ocean/mountain/architecture/dish…）

共性：三套都开 `rejectBlurry + rejectOverOrUnderexposed + rejectClosedEyes`。

## 6. 对「AI 摄影管家」的可借鉴设计（思想层面，需独立实现）

| 现项目问题 | Excire 的解法 | 落地建议 |
|---|---|---|
| AI 绝对分不可靠（网页截图 88 > 实拍 40） | 不靠绝对分排序 | 改为「组内相对比较」，模型只给标签不给总分 |
| 非照片内容混入 | — | 加前置 gate：非摄影内容直接剔除（Excire 靠 `error_image` + 导入校验兜底） |
| 精选 = 全局前 N 名 | `autoCullingPhotosKept` 每组留 2 | 先聚类（时间/场景/人脸），组内选代表，避免同一场景霸榜 |
| 模糊/过曝靠模型判 | `rejectBlurry` 等硬开关 | 废片判定走本地 CV（拉普拉斯方差、直方图），零成本且可复现 |
| 单一通用评分 | 5 套场景预设 | 至少做「人像 / 旅行 / 通用」三套分组参数 |
| 无用户反馈回路 | `photo_info.Stars/FlagName` 独立于算法结果 | 让用户标注与算法结果分表存，未来可做偏好学习 |

## 7. 可以立刻抄的「参数直觉」

- 连拍判定：**2 秒内**的照片视为一组（度假更严，1 秒）
- 同场景：语义向量距离 **0.25** 内聚为一类
- 同一人：人脸聚类距离 **0.35** 内聚为一类
- 每组默认保留 **2 张**
- 人脸照优先看 **眼睛/人脸清晰度**，而不是整体清晰度

---

记录的都是设计思想与参数量级，实现时用自己的代码写，不参考其源码。

## 8. 已落地到本项目（2026-10-13）

- 新增 `src/core/selection/grouping.py`：`group_records`（时间相邻 / 感知哈希相近聚类）、`select_grouped`（组内轮转取代表，每组上限 `keep_per_group` 张）。
- `analysis_controller._split_tiers` 的 tier1 由「全局前 N 名」改为「分组选优」，杜绝同一场景连拍霸榜。
- 题材预设 `SCENE_PRESETS`：通用 / 人像 / 旅行 / 活动，分别给不同的时间窗、哈希阈值、每组保留数。
- 健壮性：拍摄时间缺失（无 EXIF 且读不到 mtime）返回 `None`，不参与时间并组——否则会被误判为「同一时刻」全部并成一组。
- 测试 `tests/test_grouping.py` 5 条；全量 532 passed。

### 第二轮（同日）

- **组内排序改为「AI 审美分为主 + 本地客观分决胜」**（`objective_rank`：清晰度 Laplacian 方差归一 + 曝光异常降权；权重 0.9 / 0.1）。
  取舍理由：专业工具在组内优先看客观指标（face_sharpness），但那是人像场景；通用场景下「清晰但构图糟」不该压过「构图好、略软」，所以客观分只做同级决胜，AI 分差大时不翻盘。
- **新增标注层 `src/core/photo_marks.py`**（星级 / 旗标 pick·reject / 色标），JSON 落盘、按绝对路径索引，与 `work_meta` 同目录同风格。
  `_split_tiers` 里标了 reject 的照片不再进精选——人工判断优先于算法推荐。这也是将来做偏好学习的标注底子。
- 新增测试 8 条；全量 **540 passed**。
- 待接：~~界面上的打星 / 标旗入口~~ → 见第三轮。

### 第三轮（同日）：旗标 / 色标接入界面（方案 A：不推翻在用的星级/收藏）

背景纠偏：项目里**早有一套在用的收藏/星级**（`SettingsManager` 的 `get_gallery_ratings`/`get_gallery_favorites`，查看器星级按钮、键盘 1-5、角标、筛选/排序全齐），与 `photo_marks` 的 stars/favorite 功能重叠。若把星级也迁到 `photo_marks` 会造出双星系统、还要改一片在用代码——违背「简洁/精准」。故选 A：**只用 `photo_marks` 接它多出来的「旗标 pick·reject + 色标」**，星级/收藏继续用 SettingsManager 不动。

- 查看器底部加 pick/reject 按钮 + 6 色标 swatch；快捷键 `[`=pick、`]`=reject；再点一次=清除。色标只用按钮（不占键盘，避免与星级 1-5 冲突）。
- 信号 `flag_set`/`color_set` 回传 GalleryPage → `photo_marks.set_flag/set_color` 持久化 + `_refresh_badge` 局部重画；查看器关闭整体 `_rebuild_grid` 兜底筛选。
- 角标：左上画旗标圆标（pick 绿勾 / reject 红叉），色标画整图内侧描边；色板 `_COLOR_HEX` 查看器/角标共用。
- 筛选加「精选 pick ✓ / 淘汰 reject ✕」两项，按 `photo_marks` 旗标过滤。
- **坑（已修）**：`photo_marks.get()` 内部 `_entry` 会给未标注照片插一条空记录；网格要给每张图画角标，用 `get()` 会把 json 撑成「全库各一条空记录」。新增只读 `peek()`（不建条目、不落盘），批量只读一律走 `peek`。测试 `test_peek_does_not_create_entry` 守住这条。
- 全量 **559 passed**。

### 第四轮（同日）：groupByContent 内容词表

- **纠偏（免得重复造）**：Excire 第①阶段「硬过滤」（模糊/过曝/去重/分辨率）项目里**早就实现**了——`src/core/preprocessing/quality_filter.py`（`filter_photos`，含 RAW 豁免：RAW 动态范围可后期恢复、Laplacian 对夜景失灵，不误杀），且 `analysis_controller.py` 已调用（candidates/rejected 分流，废片带 reject_reason）。所以这条不用再抄。
- 本轮抄 `groupByContent`（关键词命中按题材并组）：`grouping.py` 新增 `SCENE_KEYWORDS`（人像/旅行/活动主体词表，**一律 2 字以上**——单字会在 tag 里误命中，海→上海/海报）、`content_key(rec, keywords)`（从 `rec.ai` 的 category + publish.tags 命中，一张照片只归一个内容组）、`group_records(..., keywords=None)`（命中同主体的照片**跨时间并组**；`keywords=None` 行为同旧版）、`detect_scene(records)`（按主力 AI 类别猜题材选词表）。
- `_split_tiers` 按题材选词表传给 `select_grouped(photos, top_n, keywords=...)`。**只加内容维度，不动 time/phash 分组阈值**（仍 2s/8/2）——精准修改，不顺手改在用的东西。
- **信号局限（诚实记录）**：分析阶段 `rec.ai` 只有 category（粗：人像/风景/美食…）+ publish.tags（偏风格，如"胶片风"），没有细粒度主体词；所以内容分组的实际命中率取决于模型往 publish.tags 里写了什么。要更强需接 `tagger`（ai_tags.json，tags/scene 更细，但是另一条流水线、分析阶段没跑）。
- **仍未激活**：`SCENE_PRESETS` 的分组阈值（人像 phash 6 / 旅行 4s / 活动 keep 3）依旧休眠——`_split_tiers` 没传 `scene`，本轮也没激活它（超出「加内容维度」范围）。要激活需给分析流程加题材选择或按 detect_scene 传 scene（会改现有分组结果，得单独评估）。
- 全量 **564 passed**（分组 +5）。

### 第五轮（学习）：Excire 人脸/人物管线深挖（node-excire-api 的 CoreML 模型栈）

**模型栈**（`node_modules/node-excire-api/data/`，CoreML .mlmodel + dylib）：
- `FaceSegmenter/face_detector`（检测）→ `face_landmark_detector/shape_predictor_68_face_landmarks.dat`（**dlib 68 关键点，定位双眼**）→ `face_verifier`（同一人校验）→ `SimilarFaceExtractor/face_identifier`（**嵌入向量**，聚类用）
- `SemanticTagger/people_classifiers` + `specialized_people_classifiers`：人物属性（male/female/adult/child/solo/duo/crowd/portrait/坐/站/face…）
- `InFocusTagger/small_face_focus_classifier`：**人脸对焦判定**（face_sharpness 用专门分类器，不是拉普拉斯）
- `featurePlugins/libSimilarFaceExtractor / libFaceExtExtractor`：特征提取插件

**排序依据全量**（`ASSOCIATIVE_INDEX_*`，均为模型可算的客观量，非自由审美分）：
`AESTHETICS` / `SHARPNESS` / **`FACE_SHARPNESS`·`OVERALL_FACE_SHARPNESS`·`EYE_SHARPNESS`·`OVERALL_EYE_SHARPNESS`** / `EYES_OPEN(_SCORE)`·`EYES_CLOSED`·`ALL_EYES_CLOSED` / `SMILE(_SCORE)` / `OVEREXPOSED`·`UNDEREXPOSED`。
**所有 culling_profile 的默认 `autoCullingRecommendationAnnotations` 都是 `["face_sharpness"]`**——人脸照优先看人脸清晰度，实锤。

**`rejectClosedEyes: true` 是默认硬过滤**（与 rejectBlurry/rejectOverexposed 并列）——闭眼直接淘汰。

**数据模型**：无人脸专表；聚类结果落通用 `culling_cluster`（`RegionIds`=成员 region、`CoverId`=封面、`CullingSubCollectionType`=簇类型）；人脸特征在 ML 特征库（非 SQLite）。

**`groupByContentKeywords` 真实词表 = 人物属性词（修正第四轮的"主体词"）**：
`["male","female","adult","child","elderly","teenager","group","portrait","kneeling","lying","sitting","standing","eye","foot","hand","face","solo","duo","trio","crowd"]`——来自 people_classifiers。其中 **solo/duo/trio/crowd 可由「人脸数」直接推导（1/2/3/4+ 张脸），无需分类器**。

**对本项目的可落地项（clean-room，轻→重）：**
1. **人脸数 → solo/duo/crowd 分组**：macOS **Vision 框架** `VNDetectFaceRectangles` 原生人脸检测、**零模型**（解决 cv2 5.0.0 无 haar 数据的问题）；按人脸数分组，纠正第四轮"主体词"内容分组在人像上的偏差。
2. **人脸/眼睛区域清晰度**：Vision 人脸框 + landmark → 裁人脸/眼区 → 拉普拉斯方差，有人脸时加权进 `objective_rank`（肖像优先）。模型轻（Vision + 已有 Laplacian）。
3. **闭眼硬过滤**：landmark 眼睛 EAR 或分类器；**误杀风险**，需保守阈值。
4. **完整人脸聚类**（embed + 0.35）：需嵌入模型（dlib resnet / InsightFace），重，缓。

**macOS 关键技术点**：Vision 框架（`VNDetectFaceRectanglesRequest` / `VNDetectFaceLandmarksRequest`）原生给人脸框 + landmark，PyObjC 可调（项目已用 ctypes/objc 做过标题栏）；远比 cv2 haar（本机还缺数据）靠谱。

### 第六轮（2026-10-13）：人脸数落地（Vision）——但**没有**按人脸数并组

**先证伪一条旧结论**：第五轮写「cv2 haar 本机缺数据」。本轮实测更糟——cv2 **5.0 已移除 `CascadeClassifier`**（`AttributeError`），`cv2/data/` 里也没有级联 XML。所以 haar 路线彻底不可用，只能走 Vision。

**落地**（`src/core/faces.py` + `FaceLoader` worker + 图库筛选）：
- `VNDetectFaceRectanglesRequest` 逐张取人脸数，实测 **约 0.08s/张**（8 张合计 1.45s，首张含预热 0.86s）；零模型、零下载。
- 两级缓存（内存 memo + `face_counts.json`），mtime 失效；`warm()` 供工作线程批量补齐、末尾一次性落盘。
- **判定不出就报 `UNKNOWN=-1`，不猜**：缺 Vision 绑定 / 解码失败 / 非图片一律 -1，且不写入缓存（依赖就位后还能重算）。筛选时 -1 既不算「有人脸」也不算「单人」。
- 界面：图库筛选加「单人」「合影 2+」两项；相册簿首屏智能入口加同名两个按钮（与「有定位」同款——不预读张数，点了才后台识别，先吃缓存）。
- 依赖：`pyobjc-framework-Vision`（仅 macOS，requirements 用 `sys_platform == "darwin"` 标记；Windows 不装，faces.py 整体降级为未知，其余功能不受影响）。

**⚠️ 关键取舍：没有把「人脸数」接进 `group_records` 的内容并组**（与第五轮设想的「按人脸数分组纠正内容分组偏差」不同）。原因：
- 第四轮的 `groupByContent` 语义是**跨时间**把命中同一主体词的照片并成一组。人脸数只区分「几个人」，不区分「哪个人」——把 `solo` 当内容键，会让一场婚礼里 200 张单人像**全部并成一组**，而 `select_grouped` 每组最多出 `keep_per_group`(2) 张 → 精选里只剩 2 张人像，是**严重回归**。
- 所以人脸数在本项目里的正确用法是**分类与筛选**（单人/合影），以及后续「人脸/眼睛清晰度」的加权依据（第五轮可落地项 2），而不是内容并组键。这一条与 Excire 的词表用法不同——它的 `groupByContentKeywords` 里确实有 solo/duo/crowd，但那是它自己的分组语义，照搬到本项目会翻车。

### 第七轮（同日）：人脸区域清晰度加权（笔记可落地项 2）

- `faces.py` 顺手把**最大那张脸的清晰度**一起算出来（Vision 给人脸框 → 按归一化坐标裁到灰度小图上 → 复用 `blur_detect.blur_score` 算 Laplacian 方差），**与整体清晰度同量纲**（都在 `load_gray_small(512)` 上算、同一个函数），所以两者可直接比较/加权。缓存字段加 `blur`（无脸/裁切失败记 null）。
- `grouping.objective_rank`：**有人脸清晰度数据时以人脸为主**——`0.7 × 人脸 + 0.3 × 整体`（`FACE_SHARPNESS_WEIGHT`）。理由：人脸照该看脸清不清楚，整体清晰度会被背景纹理带偏，把「脸糊了、背景锐」的帧抬上去——这正是 Excire 把 `face_sharpness` 设为默认推荐依据的原因。
- **性能红线**：选片循环里只查缓存（`faces.cached_blur`，dict 查 + 一次 stat），**绝不触发检测**；没有数据就退回原来的整体清晰度，行为与旧版完全一致（有单测守着）。检测只发生在图库后台 worker 里（用户点「单人/合影」或切筛选时）。
- 边界：`blur >= 900` 是「无法评估」的哨兵值（会返回 999），人脸清晰度**不**沿用这个哨兵——算不出就记 null，否则会把好照片按中位 50 拉低。

### 第八轮（同日）：疑似闭眼——**做成了复核筛选，没做成硬过滤**

**先标定，再定阈值**（没有真值标签，不能凭感觉取数）：
- 用 `VNDetectFaceLandmarksRequest` 取眼睛点云，算「点云外接框的高/宽」比。**不照搬 dlib 的 6 点 EAR 顺序**——Vision 没承诺点的排列语义，按 dlib 顺序取点会算错；用外接框宽高比与顺序无关。
- 在真实样本（52 张照片、78 只眼睛）上实测分布：中位 **0.298**，四分位 0.257–0.333，下尾稀疏——**只有 1 只 < 0.15，下一档就到 0.199**。据此取 `EYE_CLOSED_ASPECT = 0.15`：本样本里只圈出 1.3%，宁漏勿错。
- 耗时：landmarks 请求实测 **51 ms/张**，比原来的 rectangles 请求（61 ms/张）还略快 → 直接换成 landmarks，一次请求同时拿到人脸框 + 眼睛，不再跑第二遍。

**⚠️ 与 Excire 的关键差异（有意为之）**：Excire 的 `rejectClosedEyes` 是**默认硬过滤**（闭眼直接淘汰）。本项目**不做自动淘汰**，只提供筛选入口「疑似闭眼（复核）」。理由：
- 闭眼判定在侧脸/低头/大角度时本来就不可靠（样本里还出现 3.5–4.6 的异常高值，说明部分姿态下点云本身就不稳）；
- 这个工具会**真把照片移进废纸篓**，误杀的代价远高于多留一张备选；
- 所以定位是「帮你把可疑的那 1% 圈出来，你自己看一眼」——筛选器 tooltip 里也写明了「不会自动淘汰任何照片」。

**实现**：`faces.py` 加 `EYE_CLOSED_ASPECT` / `eyes_closed()`（纯函数，None=不确定→False）/ `cached_eye()`；缓存字段加 `eye`；图库筛选加「疑似闭眼（复核）」；相册簿首屏加同名入口。**只查缓存、不触发检测**这条红线不变。

### 第九轮（同日）：同一人聚类（`VNCreateFaceprintRequest`）——最后一项目落地

**先证伪「必须引入嵌入模型」**：笔记第 4 项原判「需嵌入模型（dlib/InsightFace），重，缓」。实测 macOS Vision **自带** `VNCreateFaceprintRequest`（128 维人脸特征），**零新依赖**（`pyobjc-framework-Vision` 第六轮已装）。
- 坑：类名不是 `VNGenerateFaceprintRequest`（猜错会 `AttributeError`）；取值接口是 `fp.descriptorData()`（NSData，128×float32），`fp.elementCount()` 给维度。

**标定（错了两版才定下来——教训按顺序记）**：
1. ❌ 用**文件 mtime** 当「同一次连拍」的分组依据 → 复制过来的照片 mtime 全是拷贝时间，分组等于随机，组内/组外距离完全重叠（0.874 vs 0.819），得出「不可分离」的错误结论。
2. ❌ 改用 `shoot_time`（**EXIF**）后，把「不同次连拍」当「不同人」→ 其实多是**同一个人的不同时刻**，估出的下界 0.149 也不可信，据此把阈值定成 0.2；后来改成 0.35 仍是拍脑袋。
3. ✅ **肉眼核对照片才算真值**。逐对看代表照片，得到已确认的边界：
   - 「同一人」实测到 **0.202 / 0.223 / 0.373 / 0.451 / 0.584**（最后一个是严重过曝+旋转的同一张脸）
   - 「不同人」实测**最小 0.917**（老人 × 年轻人，9 对里最近的一对）
   - 903 对人脸距离的直方图里，**0.65~0.80 是空带（0 对）** → 阈值取空带中央 **0.7**
4. 实测效果：0.5 与 0.7 结果完全相同（52 张真实照片 → **4 组：32/8/2/1**，与这组照片的实际人物数吻合）；0.35 会拆成 12 组（已确认同人的三对都被拆开）。
5. ⚠️ **残留不确定**：0.40~0.65 那一带同人与不同人的距离是**重叠**的（连拍同一人 0.451 与另一人可能落在同一区间），单靠一个全局阈值分不干净——所以「人物」只用于浏览，**绝不用于批量删除**，UI 与 tooltip 都写明这一点。

**顺带修掉一个算法缺陷**：贪心在线聚类是**单向**的——后来的点若离某簇更近就并进去、把该簇质心拉走，两簇可能停在阈值内却永不合并（同一人被拆开）。新增 `_merge_close()`：反复合并「质心距离 ≤ 阈值」的两簇直到稳定。**先验证它不是死代码**：随机 4000 组算例里 175 次（4.4%）确实改变了结果；并留了一个确定性算例做单测（`[0.083, 0.494, 0.299]`，阈值 0.35：贪心 2 组 → 合并 1 组）。

**实现**：`faces.py` 加 `read_faceprints()` / `cached_faceprints()` / `warm_faceprints()` / `cluster_people()` / `_merge_close()`；特征单独存 `faceprints.json`（128 维向量不该塞进 `face_counts.json` 把常用缓存撑肥，存盘时保留 4 位小数压体积）；新 worker `FacePrintLoader`；相册簿首屏加「人物」入口 → 复用同一个列表控件渲染人物组（封面用该组第一张照片），双击进入某人的照片。

**⚠️ 有意偏离 Excire（同第八轮的理由）**：Excire 的 `groupByPeople` 参与**选片分组**（同一个人并成一组，组内只留 N 张）。本项目**不接进 `group_records`**——理由与第六轮相同：内容/人物并组是**跨时间**合并，会把一个人的所有照片并成一组、`select_grouped` 每组只出 `keep_per_group`(2) 张，精选里就只剩 2 张他。所以「人物」只做**浏览/筛选**；UI 文案与 tooltip 都写明「可能把少数不同人并组，仅用于浏览」，**不参与任何删除**。

**验收**：全量 **646 passed**（637 + 9）。

**四项目全部落地**：1 人脸数 ✅ / 2 人脸清晰度加权 ✅ / 3 疑似闭眼（复核）✅ / 4 同一人聚类（浏览）✅。
