# ToUnicode PR (`fix/tounicode-copy`) 后续待办

记录时间: 2026-08-09. 状态: 未开始 commit (用户指示先不着急).

## 背景

- `fix/tounicode-copy` 分支 (commit `3c6508a`, 基于干净 origin/main, 单提交) 的 PR 已由用户在网页手动提交.
- 上游 review AI 意见: 数组形式 bfrange、死代码、体积.
- 用户此前决定不再回应 review AI, 改动作为本地补丁在 `personal` 分支继续用. 但现在可能想把已实现的大小修复补进该 PR.

## 当前工作树已完成的改动 (personal 分支, 均在 `pdf_creater.py`)

1. **bfrange 压缩** — `make_tounicode` 由全量 bfchar 改为 bfrange+bfchar 压缩.
   使用紧凑形式 `beginbfrange <start> <end> <dst>`, 不是 review AI 批评的数组形式.
   实测: 输出文件 28.4MB → 19.5MB, ToUnicode 缩减约 5.5x, 直接回应 review 的"体积"意见.
2. **surrogate pair 修复** — 已编码的 surrogate pair (high 在 0xD800-0xDBFF 且 low 在 0xDC00-0xDFFF) 不再当作 codepoint 二次编码, 修复复制变 `???` (U+FFFD).
3. `reproduce_one_font` 注释更新 (解释为何全量发射 + bfrange 压缩).

## 待办

- [ ] 把上述 3 处改动应用到 `fix/tounicode-copy` 分支.
      **不含** glossary CSV `newline=""` 改动 (那是另一个 PR `fix/glossary-csv-crlf` 的内容, 不要混入).
- [ ] 决策: 3 处改动合成 1 个 commit, 还是拆成 2 个 (bfrange 压缩 / surrogate 修复).
- [ ] commit 消息用英文, 不带 Claude Co-Authored-By 署名 (fix/* 分支约定).
- [ ] push 到 `myfork`, PR 自动更新.

## 验证记录 (bfrange 压缩 + surrogate 修复后)

- `不匹配的字体数: 0 / 125` (映射与 BEFORE 完全一致).
- `兼容字符泄漏: NONE`.
- `AFTER: file=19.5MB  ToUnicode=5539KB  缩减 5.5x`.
- 测试脚本: `tasks/_test_reproduce.py`, `tasks/_debug_tounicode.py`.

## 附注

- 体积真正元凶是字体重复嵌入 (20 个 part × 805KB ≈ 16MB 冗余), 不是 ToUnicode 也不是字体选型.
  若论文不需要拆分, `tasks/config.json` 里 `"max_pages_per_part": null` 即可单 part 单字体副本, 体积最省.
- ~~死代码 `parse_truetype_data` + `import io` / `import freetype` 仍存在, 与 `tasks/PATCHES.md` 声称的已删除不符, 待定是否清理.~~ **用户决定: 不在我们的修改范围内, 是项目其他人留下的, 不删不改也不提.**

- `tasks/PATCHES.md` 的 ToUnicode 段落还记录着旧的"完整保留 cmap (全量 bfchar)"描述, 与当前 bfrange 实现不一致, 待更新.
