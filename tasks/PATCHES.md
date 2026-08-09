# BabelDOC v0.6.2 本地补丁

更新 BabelDOC 后需检查以下修复是否已在上游合并, 未合并则需重新手动修补.

## 文件句柄未释放 (Windows PermissionError)

文件: `babeldoc/format/pdf/high_level.py`

`Document` / `pymupdf.open` 打开后未调用 `close()`, Windows 上导致源 PDF 文件句柄泄漏, 翻译后无法移动/删除.

修复位置 (均改为 `with` 语句):

1. `check_metadata(Document(...))` 调用处
2. `migrate_toc` 中的 `old_doc` 和 `new_doc`
3. `add_metadata` 中的 `pymupdf.open(path)`
4. `fix_cmap` 中的 `pymupdf.open(path)`
5. 分块路径 (`max_pages_per_part > 1`): `original_doc` 裸打开源 PDF 后从不 close, 锁住源文件, 导致管线 `shutil.move` 到 done 时 PermissionError, 只能复制残留. 现于 part 循环 except 内与 merge 前显式 `close()`; 每 part 的 `temp_doc` 在 `safe_save`/assert 后 `close()`. 此路径随 1000 页分块 (第一次启用 split) 才暴露, 所以之前 4 处修复没覆盖到.

## 复制中文乱码 (ToUnicode 规范化)

文件: `babeldoc/format/pdf/document_il/backend/pdf_creater.py`

子集化字体 (如 `BYRZRA+Source Han Serif CN Regular`) 在 `reproduce_cmap` 里因
`font[3] in FONT_NAMES` 检查永远失败而完全空转, 导致 ToUnicode 中的 CJK
兼容表意文字 (U+F900-U+FAFF) 和康熙部首 (U+2F00-U+2FD5) 从未被规范化为标准码位,
浏览器复制时产生 `年`(年) 等异常字符. 另外 `reproduce_one_font` 用
`parse_truetype_data` (仅保留有轮廓字形) 过滤, 会把实际用到的无轮廓字形从
ToUnicode 中删掉, 制造新的 gap.

修复:

1. `reproduce_cmap` 过滤条件改为 `font[3].split("+", 1)[-1] in FONT_NAMES`, 支持子集前缀
2. `reproduce_one_font` 不再读取字体文件按轮廓过滤, 改为规范化并完整保留解析出的 cmap,
   并加空 cmap 防护
3. `apply_normalization` 由 NFD 改为 NFKC (可分解康熙部首), 并增加多字符结果防护
4. 删除死代码 `parse_truetype_data` 及其未使用的 `import io` / `import freetype`

## 打破 2048 max_tokens 硬上限 (思考模型截断)

文件: `babeldoc/translator/translator.py`, `babeldoc/tools/executor/translator.py`

思考/推理模型会把推理 token 一并计入 `max_tokens`, `do_llm_translate` 里硬编码的
`max_tokens=2048` 会截断最终译文 (实测同一长文本: 2048 时 finish=length 仅出 331 字,
省略时 finish=stop 完整出 3802 字). 本补丁用于日常管线 `tasks/translate_pdfs.py`.

修复:

1. `OpenAITranslator.__init__` 新增 `max_tokens=None` 参数并存储; `do_llm_translate`
   改为 `None` 时省略该字段 (交给 API 用模型自身上限), 非 None 时才显式传入
2. `tasks/translate_pdfs.py` 的 `create_translator` 读取 `config["max_tokens"]` 透传;
   `tasks/config.json` 现设为 `128000` (glm-5.2 经 volces/ark 实测的**输出上限**, 传更高如 200000 会 400)
3. `ExecutorTranslator` (CLI 网关代理模式, 日常管线不用) 的 body 去掉硬编码 `max_tokens: 2048`

副作用: 硬编码上限移除后, 之前因 2048 截断而失败的 glm-5.2 术语提取理论上也能恢复,
若需可把 `config.json` 的 `auto_extract_glossary` 改回 `true` 再试.

## 管线术语表导入 (tasks/translate_pdfs.py)

BabelDOC 本身支持 `--glossary-files` 导入术语表, 但日常管线 `tasks/translate_pdfs.py`
直接用 Python API, 之前写死 `glossaries=[]` 用不上. 现给管线补上:

1. 新增 `load_glossaries(config)`: 读 `config["glossary_files"]`, 支持逗号分隔的
   CSV 文件路径 (相对 tasks/ 解析) 或一个目录路径 (加载目录下所有 `*.csv`)
2. `batch_translate` 启动时加载一次, 经 `translate_single_pdf` 传给
   `build_translation_config` → `TranslationConfig(glossaries=...)`
3. `tasks/config.json` 设 `"glossary_files": "glossary"`, 指向新建的
   `tasks/glossary/` 目录; 往里丢 `*.csv` 即可生效
4. CSV 格式与内置一致: 必需列 `source, target`, 可选列 `tgt_lng`
   (不等于 `lang_out` 的条目自动跳过); 自动提取落盘的 CSV 可直接改后复用

## 术语表 CSV 双重换行 (Excel 空行)

`Glossary.to_csv()` 用 `csv.DictWriter`, 默认行终止符是 `\r\n`; 而写文件用
`open(..., encoding="utf-8-sig")` 未加 `newline=""`, Windows 文本模式把每个 `\n`
再翻译成 `\r\n`, 于是生成 `\r\r\n`. 文本编辑器折叠显示正常, Excel 却把多余的
`\r` 当空行, 每行之间出现空行.

修复: 写 CSV 的两处 `open()` 加 `newline=""`:
1. `babeldoc/format/pdf/document_il/backend/pdf_creater.py` (save_auto_extracted_glossary 落盘)
2. `babeldoc/format/pdf/document_il/midend/automatic_term_extractor.py` (debug 调试路径)

已生成文件的修正方式: `data.replace(b'\r\r\n', b'\r\n')` 字节级处理, 内容不变.

术语表多义词写法 (target 纯字符串透传, 模型按语境理解):
- 一个 source 只有一行 (去重按 source), 所以一词多义只能写进同一个 target.
- 推荐在 target 里带语境提示, 例如
  `alpha,超额收益(投资语境) / 截距项(回归语境) / alpha因子(因子语境),zh`
  表格呈现为 `| alpha | ... |`, glm-5.2 会按句子语境选.
- 安全字符: `/`、`()`、`;` 均可; **避开** `|`(破坏表格列) 和裸逗号 (CSV 拆列).
- 术语表是提示词强偏好 ("Always use the exact target term"), 不是机械替换;
  多义词交给模型按语境判断, 无歧义专有名词才适合强制统一.

## 翻译提示词精化 (流畅自由度)

动机: glm-5.2 生硬; 官方 deepseek 管线翻译仍偏死板; 而 deepseek 网页版整段
无提示词最流畅. 根因是原单段模板 Rule 1 "Keep the structure exactly unchanged"
把结构不变当作无条件最高优先, 压制了语序重组与断句.

改动:

1. `il_translator.py` 的 `PROMPT_TEMPLATE`:
   - Rule 1 改为 "Preserve the structural skeleton exactly: do NOT add, remove, or
     reorder any tags, placeholders, formula tokens, or paragraph boundaries."
   - 新增 Rule 6 "Fluency freedom": 段内人工可读文本允许调序/断行衔接/断句,
     前提是不改变含义且标签/占位符/token 不越出自己的边界; 若段落是切分片段,
     先还原其完整含义再翻译.
2. `il_translator_llm_only.py` 的 `PROMPT_TEMPLATE` (实际主路径) Structure Rule 3
   由 "may adjust word order" 强化为 "may adjust word order, join broken lines,
   and re-segment sentences".
3. 新角色经 `custom_system_prompt` 注入 (替换默认英文 role), 两个模板的
   `_build_role_block` 会自动补 "Follow all rules strictly.". 角色文本记录在
   `tasks/new_prompt.md`.
4. `tasks/_compare_models.py` 新增 `--custom-prompt` 参数, 便于不改 config 文件
   注入角色做对比测试.

对比结论 (第 3-6 页, 官方 deepseek): 赞誉整段两者都很通顺, 均无切分断句断裂
(赞誉是原子段落). 新提示词的差异: (1) 人名主动音译 "马科斯·洛佩斯·德·普拉多"
并加括号原文注; (2) 从句拆分更合中文习惯; (3) 个别用词 "容易/很容易". 整体更
"本地化" 但差距不悬殊 —— 旧批处理模板 Rule 3 本就允许调序, 官方 deepseek 已受惠.
新提示词在单段 fallback 路径与 glm-5.2 上的差异预计更明显. 是否长期启用待用户
定夺 (改动在 working tree, 未提交).
