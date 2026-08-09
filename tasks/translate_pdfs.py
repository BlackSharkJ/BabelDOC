"""批量翻译 PDF 文件脚本.

遍历指定目录下的所有 PDF 文件, 逐个调用 BabelDOC 进行翻译,
并将翻译结果输出到指定目录.

使用方式:
    uv run python tasks/translate_pdfs.py [输入目录] [输出目录]

配置文件:
    tasks/config.json - 存放 API Key 等敏感信息(已加入 .gitignore)
"""

import asyncio
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any, Final

from rich.logging import RichHandler

import babeldoc.format.pdf.high_level
from babeldoc.format.pdf.translation_config import TranslationConfig
from babeldoc.format.pdf.translation_config import WatermarkOutputMode
from babeldoc.glossary import Glossary
from babeldoc.main import create_progress_handler
from babeldoc.translator.translator import OpenAITranslator
from babeldoc.translator.translator import set_translate_rate_limiter


def setup_logging() -> None:
    """配置 Rich 风格日志, 与 babeldoc CLI 一致."""
    logging.basicConfig(level=logging.INFO, handlers=[RichHandler()])
    for name in ("httpx", "httpcore", "openai", "http11"):
        logging.getLogger(name).setLevel("CRITICAL")
        logging.getLogger(name).propagate = False
    for v in logging.Logger.manager.loggerDict.values():
        if getattr(v, "name", None) is None:
            continue
        if any(
            v.name.startswith(p)
            for p in ("pdfminer", "peewee", "httpx", "openai")
        ) or "http11" in v.name:
            v.disabled = True
            v.propagate = False


setup_logging()
logger = logging.getLogger(__name__)

SCRIPT_DIR: Final[Path] = Path(__file__).parent
CONFIG_PATH: Final[Path] = SCRIPT_DIR / "config.json"


def load_config() -> dict[str, Any]:
    """从 config.json 加载配置.

    Returns
    -------
    dict[str, Any]
        配置字典.
    """
    if not CONFIG_PATH.exists():
        logger.error(f"配置文件不存在: {CONFIG_PATH}")
        logger.error("请创建 config.json 并填入实际的 API Key")
        sys.exit(1)

    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def create_translator(config: dict[str, Any]) -> OpenAITranslator:
    """创建 OpenAI 翻译器实例.

    Parameters
    ----------
    config : dict[str, Any]
        从 config.json 加载的配置字典.

    Returns
    -------
    OpenAITranslator
        配置好的翻译器实例.
    """
    return OpenAITranslator(
        lang_in=config.get("lang_in", "en"),
        lang_out=config.get("lang_out", "zh"),
        model=config["model"],
        base_url=config["base_url"],
        api_key=config["api_key"],
        ignore_cache=config.get("ignore_cache", False),
        max_tokens=config.get("max_tokens"),
    )


def load_glossaries(config: dict[str, Any]) -> list[Glossary]:
    """从 config 的 glossary_files 加载术语表.

    glossary_files 接受:
      - 逗号分隔的 CSV 文件路径, 相对路径基于 tasks/ 目录解析;
      - 一个目录路径, 则加载该目录下所有 *.csv.

    CSV 格式与项目内置一致: 必需列 source, target; 可选列 tgt_lng
    (不匹配 lang_out 的条目会被跳过).

    Parameters
    ----------
    config : dict[str, Any]
        从 config.json 加载的配置字典.

    Returns
    -------
    list[Glossary]
        加载成功的术语表列表; 未配置或没有可用条目时返回空列表.
    """
    raw = config.get("glossary_files")
    if not raw:
        return []
    lang_out = config.get("lang_out", "zh")
    paths: list[Path] = []
    for p_str in str(raw).split(","):
        p = Path(p_str.strip())
        if not p.is_absolute():
            p = SCRIPT_DIR / p
        if p.is_dir():
            paths.extend(sorted(p.glob("*.csv")))
        elif p.is_file():
            paths.append(p)
        else:
            logger.warning(f"术语表路径不存在: {p}")
    glossaries: list[Glossary] = []
    for fp in paths:
        try:
            glossary_obj = Glossary.from_csv(fp, lang_out)
        except Exception as e:
            logger.error(f"加载术语表失败 {fp}: {e}")
            continue
        if glossary_obj.entries:
            glossaries.append(glossary_obj)
            logger.info(
                f"已加载术语表 '{glossary_obj.name}': {len(glossary_obj.entries)} 个术语"
            )
        else:
            logger.info(f"术语表 '{fp.stem}' 无匹配目标语言 {lang_out} 的条目")
    return glossaries


def build_translation_config(
    input_file: str,
    output_dir: str,
    translator: OpenAITranslator,
    config: dict[str, Any],
    glossaries: list[Glossary],
) -> TranslationConfig:
    """构建单个 PDF 的翻译配置.

    Parameters
    ----------
    input_file : str
        输入 PDF 文件路径.
    output_dir : str
        输出目录路径.
    translator : OpenAITranslator
        翻译器实例.
    config : dict[str, Any]
        从 config.json 加载的配置字典.
    glossaries : list[Glossary]
        导入的术语表列表, 保证术语翻译一致.

    Returns
    -------
    TranslationConfig
        翻译配置对象.
    """
    watermark_mode = config.get("watermark_output_mode", "no_watermark")
    watermark_output_mode = {
        "watermarked": WatermarkOutputMode.Watermarked,
        "no_watermark": WatermarkOutputMode.NoWatermark,
        "both": WatermarkOutputMode.Both,
    }.get(watermark_mode, WatermarkOutputMode.NoWatermark)

    max_pages_per_part = config.get("max_pages_per_part")
    split_strategy = None
    if max_pages_per_part:
        split_strategy = TranslationConfig.create_max_pages_per_part_split_strategy(
            max_pages_per_part
        )

    from babeldoc.docvision.doclayout import DocLayoutModel

    doc_layout_model = DocLayoutModel.load_onnx()

    return TranslationConfig(
        input_file=input_file,
        font=None,
        pages=config.get("pages"),
        output_dir=output_dir,
        translator=translator,
        term_extraction_translator=translator,
        debug=config.get("debug", False),
        lang_in=config.get("lang_in", "en"),
        lang_out=config.get("lang_out", "zh"),
        no_dual=config.get("no_dual", False),
        no_mono=config.get("no_mono", False),
        qps=config.get("qps", 4),
        formular_font_pattern=config.get("formular_font_pattern"),
        formular_char_pattern=config.get("formular_char_pattern"),
        split_short_lines=config.get("split_short_lines", False),
        short_line_split_factor=config.get("short_line_split_factor", 0.8),
        doc_layout_model=doc_layout_model,
        skip_clean=config.get("skip_clean", False),
        dual_translate_first=config.get("dual_translate_first", False),
        disable_rich_text_translate=config.get("disable_rich_text_translate", False),
        enhance_compatibility=config.get("enhance_compatibility", False),
        use_alternating_pages_dual=config.get("use_alternating_pages_dual", False),
        report_interval=config.get("report_interval", 0.1),
        min_text_length=config.get("min_text_length", 5),
        watermark_output_mode=watermark_output_mode,
        split_strategy=split_strategy,
        table_model=None,
        show_char_box=config.get("show_char_box", False),
        skip_scanned_detection=config.get("skip_scanned_detection", False),
        ocr_workaround=config.get("ocr_workaround", False),
        custom_system_prompt=config.get("custom_system_prompt"),
        working_dir=None,
        add_formula_placehold_hint=config.get("add_formula_placehold_hint", False),
        disable_same_text_fallback=config.get("disable_same_text_fallback", False),
        glossaries=glossaries,
        pool_max_workers=config.get("pool_max_workers"),
        auto_extract_glossary=config.get("auto_extract_glossary", True),
        auto_enable_ocr_workaround=config.get("auto_enable_ocr_workaround", False),
        primary_font_family=config.get("primary_font_family"),
        only_include_translated_page=config.get("only_include_translated_page", False),
        save_auto_extracted_glossary=config.get("save_auto_extracted_glossary", False),
        enable_graphic_element_process=True,
        merge_alternating_line_numbers=True,
        skip_translation=False,
        skip_form_render=config.get("skip_form_render", False),
        skip_curve_render=config.get("skip_curve_render", False),
        only_parse_generate_pdf=False,
        remove_non_formula_lines=config.get("remove_non_formula_lines", False),
        non_formula_line_iou_threshold=config.get(
            "non_formula_line_iou_threshold", 0.9
        ),
        figure_table_protection_threshold=config.get(
            "figure_table_protection_threshold", 0.9
        ),
        skip_formula_offset_calculation=False,
        metadata_extra_data=None,
        term_pool_max_workers=config.get("term_pool_max_workers"),
    )


def collect_pdf_files(input_dir: Path, done_dir: Path | None = None) -> list[Path]:
    """收集目录下所有 PDF 文件, 按文件名排序.

    Parameters
    ----------
    input_dir : Path
        输入目录路径.
    done_dir : Path | None
        已完成目录路径, 其中存在的同名文件会被跳过.

    Returns
    -------
    list[Path]
        PDF 文件路径列表.
    """
    if not input_dir.exists():
        logger.error(f"输入目录不存在: {input_dir}")
        sys.exit(1)

    done_names: set[str] = set()
    if done_dir is not None and done_dir.exists():
        done_names = {f.name for f in done_dir.glob("*.pdf")}

    pdf_files = [
        f for f in sorted(input_dir.glob("*.pdf")) if f.name not in done_names
    ]

    skipped = len(list(input_dir.glob("*.pdf"))) - len(pdf_files)
    if skipped:
        logger.info(f"跳过 {skipped} 个已完成的文件")

    if not pdf_files:
        logger.warning(f"在 {input_dir} 中没有待翻译的 PDF 文件")
    else:
        logger.info(f"找到 {len(pdf_files)} 个 PDF 文件")

    return pdf_files


async def translate_single_pdf(
    pdf_path: Path,
    output_dir: Path,
    translator: OpenAITranslator,
    config: dict[str, Any],
    glossaries: list[Glossary],
) -> dict[str, Any]:
    """翻译单个 PDF 文件.

    Parameters
    ----------
    pdf_path : Path
        PDF 文件路径.
    output_dir : Path
        输出目录路径.
    translator : OpenAITranslator
        翻译器实例.
    config : dict[str, Any]
        配置字典.

    Returns
    -------
    dict[str, Any]
        翻译结果, 包含成功标志和相关信息.
    """
    logger.info(f"开始翻译: {pdf_path.name}")

    translation_config = build_translation_config(
        input_file=str(pdf_path),
        output_dir=str(output_dir),
        translator=translator,
        config=config,
        glossaries=glossaries,
    )

    def nop(_x: Any) -> None:
        pass

    getattr(translation_config.doc_layout_model, "init_font_mapper", nop)(
        translation_config
    )

    progress_context, progress_handler = create_progress_handler(
        translation_config, show_log=False
    )

    try:
        with progress_context:
            async for event in babeldoc.format.pdf.high_level.async_translate(
                translation_config
            ):
                progress_handler(event)

                if event["type"] == "finish":
                    result = event["translate_result"]
                    logger.info(f"翻译完成: {pdf_path.name}")
                    return {"success": True, "file": pdf_path.name, "result": result}

                if event["type"] == "error":
                    error_msg = event["error"]
                    logger.error(f"翻译出错 [{pdf_path.name}]: {error_msg}")
                    return {
                        "success": False,
                        "file": pdf_path.name,
                        "error": error_msg,
                    }

    except Exception as e:
        logger.error(f"翻译异常 [{pdf_path.name}]: {e}", exc_info=True)
        return {"success": False, "file": pdf_path.name, "error": str(e)}

    return {"success": False, "file": pdf_path.name, "error": "未知错误"}


async def batch_translate(
    input_dir: Path,
    output_dir: Path,
    config: dict[str, Any],
    *,
    move_on_success: bool = False,
) -> None:
    """批量翻译目录下所有 PDF 文件.

    Parameters
    ----------
    input_dir : Path
        包含 PDF 文件的输入目录.
    output_dir : Path
        翻译结果输出目录.
    config : dict[str, Any]
        从 config.json 加载的配置字典.
    move_on_success : bool
        翻译成功后是否将源文件移动到 done 目录. 仅默认输入目录时启用.
    """
    babeldoc.format.pdf.high_level.init()

    output_dir.mkdir(parents=True, exist_ok=True)
    done_dir: Path | None = None
    if move_on_success:
        done_dir = input_dir.parent / "done"
        done_dir.mkdir(parents=True, exist_ok=True)

    translator = create_translator(config)
    set_translate_rate_limiter(config.get("qps", 4))
    glossaries = load_glossaries(config)

    pdf_files = collect_pdf_files(input_dir, done_dir)
    if not pdf_files:
        return

    results: list[dict[str, Any]] = []
    for i, pdf_path in enumerate(pdf_files, 1):
        logger.info(f"--- 进度: {i}/{len(pdf_files)} ---")
        result = await translate_single_pdf(
            pdf_path, output_dir, translator, config, glossaries
        )
        results.append(result)

        # 仅默认输入目录下的文件在翻译成功后移动到 done 目录
        if result["success"] and done_dir is not None:
            dest = done_dir / pdf_path.name
            try:
                shutil.move(str(pdf_path), str(dest))
                logger.info(f"已移动到 done: {pdf_path.name}")
            except PermissionError:
                # move 内部的 copy 已完成, 只是源文件句柄未释放导致删除失败
                logger.warning(f"源文件被占用无法删除, 已复制到 done: {pdf_path.name}")

    # 汇总报告
    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count
    logger.info("=" * 50)
    logger.info(
        f"翻译完成! 总计: {len(results)}, 成功: {success_count}, 失败: {fail_count}"
    )

    if fail_count > 0:
        failed_files = [r["file"] for r in results if not r["success"]]
        logger.info(f"失败文件: {failed_files}")

    logger.info(f"翻译 Token 消耗: {translator.token_count.value}")


def main() -> None:
    """主入口函数."""
    config = load_config()

    input_dir = SCRIPT_DIR / "input"
    output_dir = SCRIPT_DIR / "output"
    use_default_input = True

    if len(sys.argv) >= 2:
        input_dir = Path(sys.argv[1])
        use_default_input = False
    if len(sys.argv) >= 3:
        output_dir = Path(sys.argv[2])

    logger.info(f"输入目录: {input_dir}")
    logger.info(f"输出目录: {output_dir}")

    if sys.platform in ("darwin", "win32"):
        import multiprocessing as mp

        mp.set_start_method("spawn", force=True)

    asyncio.run(
        batch_translate(
            input_dir, output_dir, config, move_on_success=use_default_input
        )
    )


if __name__ == "__main__":
    main()
