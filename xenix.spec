# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import os
import platform
import sys
import tomllib

from PyInstaller.utils.hooks import copy_metadata, collect_all, collect_data_files, collect_dynamic_libs


macos = sys.platform == "darwin"
project_root = Path.cwd()
src_root = project_root / "src"
scripts_root = project_root / "scripts"
sys.path.insert(0, str(scripts_root))
from vector_bundle import write_vector_bundle

release = tomllib.loads((project_root / "release.toml").read_text(encoding="utf-8"))
target = release["editions"][os.environ.get("XENIX_PACKAGE_EDITION", "self-hosted")]
application = release["application"] | target
bundle_name = Path(application["main_exe"]).stem
xgboost_binaries = collect_dynamic_libs("xgboost")
xgboost_datas = collect_data_files("xgboost", includes=["VERSION", "py.typed"])
polars_binaries = collect_dynamic_libs("_polars_runtime_compat")
polars_datas = (
    collect_data_files("polars")
    + collect_data_files("_polars_runtime_compat")
    + collect_data_files("fastexcel")
)
skill_catalog = src_root / "xenix" / "services" / "agent" / "skills" / "catalog.json"
prepared = project_root / ".runtime" / "answer-ui"
answer_runtime = [] if macos else [
    (str(prepared / "worker.cjs"), "xenix/answer-ui"),
    (str(prepared / "node_modules"), "xenix/answer-ui/node_modules"),
]
knowledge_binaries = []
knowledge_datas = []
knowledge_hiddenimports = []
for package_name in (
    "anydoc",
    "docling_core",
    "lancedb",
    "pypdfium2",
    "pikepdf",
    "docx",
    "pptx",
    "zstandard",
    "msoffcrypto",
):
    package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
    knowledge_datas += package_datas
    knowledge_binaries += package_binaries
    knowledge_hiddenimports += package_hiddenimports

knowledge_datas += copy_metadata("firecrawl-anydoc")
# The frozen metadata finder must answer lancedb's version lookup even
# though the importable code is supplied by the component finder.
knowledge_datas += copy_metadata("lancedb")


def collect_xenix_worker_source():
    source_root = src_root / "xenix"
    entries = []
    for path in sorted(source_root.rglob("*")):
        if not path.is_file():
            continue
        relative_path = path.relative_to(source_root)
        if relative_path.parts[:3] == ("services", "agent", "skills") or relative_path == Path("headless.py"):
            continue
        if "__pycache__" in relative_path.parts or path.suffix == ".pyc":
            continue
        entries.append((str(path), str(Path("xenix_worker_source") / "xenix" / relative_path.parent)))
    return entries

a = Analysis(
    [str(project_root / target["entry"])],
    pathex=[str(src_root), str(scripts_root)],
    binaries=xgboost_binaries + polars_binaries + knowledge_binaries,
    datas=[
        (str(src_root / "xenix" / "resources"), "xenix/resources"),
        (str(src_root / "xenix" / "translations"), "xenix/translations"),
        (str(skill_catalog), "xenix/services/agent/skills"),
    ]
    + answer_runtime
    + collect_xenix_worker_source()
    + xgboost_datas
    + polars_datas
    + knowledge_datas,
    hiddenimports=[
        "xenix._generated_build_info",
        "xenix._generated_release_config",
        "xenix.services.agent.chatbot_events",
        "xenix.services.agent.harness_service",
        "xenix.services.agent.skill_catalog",
        "xenix.services.agent.tool_presentations",
        "xenix.services.agent.tools",
        "xenix.services.analysis_graph",
        "xenix.services.artifact_service",
        "xenix.services.data_cleaning",
        "xenix.services.data_transform",
        "xenix.services.dataset_service",
        "xenix.services.lazy_services",
        "xenix.services.llm",
        "xenix.services.llm.tool_protocol",
        "xenix.services.llm.tool_schema",
        "xenix.services.llm.tool_registry",
        "xenix.services.ml.worker_settings",
        "xenix.services.ml_service",
        "xenix.services.ml_task_service",
        "xenix.services.embedding_service",
        "xenix.services.knowledge_canonical",
        "xenix.services.knowledge_content_store",
        "xenix.services.knowledge_derivation_service",
        "xenix.services.knowledge_import_service",
        "xenix.services.knowledge_import_worker",
        "xenix.services.knowledge_index_service",
        "xenix.services.knowledge_formats",
        "xenix.services.knowledge_task_query",
        "xenix.services.knowledge_workspace_service",
        "xenix.services.knowledge_packaged_smoke",
        "xenix.services.knowledge_pipeline",
        "xenix.services.knowledge_semantic_service",
        "xenix.services.knowledge_service",
        "xenix.services.knowledge_task_logs",
        "xenix.services.knowledge_vector_store",
        "xenix.services.paddle_ocr",
        "xenix.services.storage",
        "xenix.services.storage.layout",
        "xenix.services.storage.migrations",
        "fastexcel",
        "opentelemetry.exporter.otlp.proto.grpc.trace_exporter",
        "opentelemetry.exporter.otlp.proto.grpc.metric_exporter",
        "opentelemetry.exporter.otlp.proto.grpc._log_exporter",
        "opentelemetry.exporter.otlp.proto.http.trace_exporter",
        "opentelemetry.exporter.otlp.proto.http.metric_exporter",
        "opentelemetry.exporter.otlp.proto.http._log_exporter",
        "polars",
        "_polars_runtime_compat",
        "_polars_runtime_compat._polars_runtime",
    ] + knowledge_hiddenimports,
    hookspath=[str(scripts_root / "pyinstaller_hooks")],
    hooksconfig={},
    runtime_hooks=[],
    excludes=(["velopack"] if macos else []) + ["_polars_runtime_32", "mypy", "pytest", "_pytest", "jieba.lac_small", "jieba.analyse"],
    noarchive=False,
    optimize=0,
)
# Analyse the complete import graph first so dependencies shared by optional
# and built-in features remain available to the frozen interpreter.
vector_files = {}
if not macos:
    for module, source, kind in a.pure:
        if module.partition(".")[0] in {"pyarrow", "lancedb"}:
            path = Path(source)
            suffix = "/__init__.py" if path.name == "__init__.py" else ".py"
            vector_files[module.replace(".", "/") + suffix] = path
    a.pure = [entry for entry in a.pure if entry[0].partition(".")[0] not in {"pyarrow", "lancedb"}]

def keep_in_app(entry):
    destination, source, _ = entry
    name = Path(destination).as_posix()
    root = name.split("/", 1)[0]
    # Analysis stores the sklearn OpenMP binary in binaries and its top-level
    # alias in datas. Both must go before adding the shared runtime below.
    if macos and Path(destination).name == "libomp.dylib":
        return False
    if not macos and root in {"lancedb", "pyarrow", "pyarrow.libs"}:
        vector_files[name] = Path(source)
        return False
    # BUNDLE installs the Mac icon at the resource root.
    if name == "xenix/resources/Xenix.icns":
        return False
    if name.startswith("PySide6/translations/"):
        return name.endswith(("_en.qm", "_en_US.qm", "_zh.qm", "_zh_CN.qm", "_zh_TW.qm", "_ja.qm"))
    # Only JPEG/PNG are accepted by the image pipeline. Documents use PDFium.
    return not name.startswith(("_polars_runtime_32/", "jieba/lac_small/", "jieba/analyse/", "PIL/_avif.")) and name not in {
        "PySide6/Qt6Pdf.dll",
        "PySide6/plugins/imageformats/qpdf.dll",
    }

a.binaries = [entry for entry in a.binaries if keep_in_app(entry)]
a.datas = [entry for entry in a.datas if keep_in_app(entry)]
if not macos:
    catalog = write_vector_bundle(vector_files, Path(DISTPATH) / "knowledge-vector")
    a.datas.append(("xenix/resources/vector_catalog.json", str(catalog), "DATA"))
else:
    from macos_native import MINIMUM_MACOS, stage_arm64_bindings

    if platform.machine() == "arm64":
        stage_arm64_bindings(a.binaries, Path(workpath) / "bindings")

    # PyInstaller rewrites all OpenMP references to @rpath/libomp.dylib.
    # The copy from sklearn alone lacks symbols required by Intel XGBoost.
    runtime = Path(sys.prefix) / "share" / "xenix"
    a.binaries.append(("libomp.dylib", str(runtime / "libomp.dylib"), "BINARY"))
    a.binaries.append(("xenix-vision", str(runtime / "xenix-vision"), "BINARY"))
    a.datas.append(("licenses/LLVM-OpenMP.txt", str(runtime / "LLVM-OpenMP-LICENSE.txt"), "DATA"))
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=bundle_name,
    version=None if macos else str(project_root / "build" / "xenix-version-info.txt"),
    target_arch=platform.machine() if macos else None,
    codesign_identity=os.environ.get("XENIX_MAC_SIGN_IDENTITY") if macos else None,
    icon=str(project_root / "logo.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

if macos:
    version = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    app = BUNDLE(
        exe, a.binaries, a.datas,
        name=application["title"] + ".app",
        icon=str(src_root / "xenix" / "resources" / "Xenix.icns"),
        bundle_identifier=application["pack_id"],
        version=version,
        info_plist={
            "CFBundleVersion": version.split("+")[0].split("-")[0],
            "LSMinimumSystemVersion": MINIMUM_MACOS[platform.machine()],
            "LSApplicationCategoryType": "public.app-category.productivity",
            "CFBundleLocalizations": ["en", "zh-Hans", "zh-Hant", "ja"],
            "NSMicrophoneUsageDescription": "Xenix listens only while you record a voice message, and turns it into text.",
        },
    )
else:
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name=bundle_name,
    )
