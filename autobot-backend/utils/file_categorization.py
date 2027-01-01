# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
File categorization utility for codebase analysis tools.

Provides consistent file type detection and categorization across all
AutoBot code analysis features. Supports multiple programming languages,
frameworks, and file types.
"""

from pathlib import Path
from typing import Dict, Set

from autobot_shared.testfile_names import is_test_filename

# =============================================================================
# File Categories
# =============================================================================

FILE_CATEGORY_CODE = "code"
FILE_CATEGORY_DOCS = "docs"
FILE_CATEGORY_LOGS = "logs"
FILE_CATEGORY_BACKUP = "backup"
FILE_CATEGORY_ARCHIVE = "archive"
FILE_CATEGORY_CONFIG = "config"
FILE_CATEGORY_DATA = "data"
FILE_CATEGORY_ASSETS = "assets"
FILE_CATEGORY_TEST = "test"

# Issue #665: Category display info extracted to module-level constant
_CATEGORY_INFO: Dict[str, Dict] = {
    FILE_CATEGORY_CODE: {
        "emoji": "📄",
        "title": "Code Files",
        "description": "Source code files",
        "priority": True,
        "count_metrics": True,
    },
    FILE_CATEGORY_CONFIG: {
        "emoji": "⚙️",
        "title": "Configuration",
        "description": "Configuration files",
        "priority": True,
        "count_metrics": True,
    },
    FILE_CATEGORY_TEST: {
        "emoji": "🧪",
        "title": "Test Files",
        "description": "Test and spec files",
        "priority": True,
        "count_metrics": True,
    },
    FILE_CATEGORY_DOCS: {
        "emoji": "📝",
        "title": "Documentation",
        "description": "Documentation files",
        "priority": False,
        "count_metrics": False,
    },
    FILE_CATEGORY_LOGS: {
        "emoji": "📋",
        "title": "Log Files",
        "description": "Log and output files",
        "priority": False,
        "count_metrics": False,
    },
    FILE_CATEGORY_BACKUP: {
        "emoji": "📦",
        "title": "Backup Files",
        "description": "Backup files for rollback",
        "priority": False,
        "count_metrics": False,
    },
    FILE_CATEGORY_ARCHIVE: {
        "emoji": "🗄️",
        "title": "Archived Files",
        "description": "Archived/deprecated files",
        "priority": False,
        "count_metrics": False,
    },
    FILE_CATEGORY_DATA: {
        "emoji": "📊",
        "title": "Data Files",
        "description": "Data and dataset files",
        "priority": False,
        "count_metrics": False,
    },
    FILE_CATEGORY_ASSETS: {
        "emoji": "🖼️",
        "title": "Asset Files",
        "description": "Images, fonts, media",
        "priority": False,
        "count_metrics": False,
    },
}

_DEFAULT_CATEGORY_INFO: Dict = {
    "emoji": "❓",
    "title": "Unknown",
    "description": "Unknown file type",
    "priority": False,
    "count_metrics": False,
}

# =============================================================================
# Programming Language Extensions
# =============================================================================

# Python
PYTHON_EXTENSIONS: Set[str] = {".py", ".pyw", ".pyi", ".pyx", ".pxd"}

# JavaScript / TypeScript
JS_EXTENSIONS: Set[str] = {".js", ".mjs", ".cjs", ".jsx"}
TS_EXTENSIONS: Set[str] = {".ts", ".mts", ".cts", ".tsx"}

# Web Frontend
VUE_EXTENSIONS: Set[str] = {".vue"}
CSS_EXTENSIONS: Set[str] = {".css", ".scss", ".sass", ".less", ".styl", ".stylus"}
HTML_EXTENSIONS: Set[str] = {".html", ".htm", ".xhtml", ".shtml"}
SVELTE_EXTENSIONS: Set[str] = {".svelte"}
ASTRO_EXTENSIONS: Set[str] = {".astro"}

# Backend / Systems
RUST_EXTENSIONS: Set[str] = {".rs"}
GO_EXTENSIONS: Set[str] = {".go"}
JAVA_EXTENSIONS: Set[str] = {".java"}
KOTLIN_EXTENSIONS: Set[str] = {".kt", ".kts"}
SCALA_EXTENSIONS: Set[str] = {".scala", ".sc"}
CSHARP_EXTENSIONS: Set[str] = {".cs", ".csx"}
CPP_EXTENSIONS: Set[str] = {
    ".cpp",
    ".cc",
    ".cxx",
    ".c++",
    ".hpp",
    ".hh",
    ".hxx",
    ".h++",
    ".h",
    ".c",
}
SWIFT_EXTENSIONS: Set[str] = {".swift"}
RUBY_EXTENSIONS: Set[str] = {".rb", ".rake", ".gemspec"}
PHP_EXTENSIONS: Set[str] = {
    ".php",
    ".phtml",
    ".php3",
    ".php4",
    ".php5",
    ".php7",
    ".phps",
}
PERL_EXTENSIONS: Set[str] = {".pl", ".pm", ".pod", ".t"}

# Shell / Scripting
SHELL_EXTENSIONS: Set[str] = {".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh", ".tcsh"}
POWERSHELL_EXTENSIONS: Set[str] = {".ps1", ".psm1", ".psd1"}
BAT_EXTENSIONS: Set[str] = {".bat", ".cmd"}

# Data / Query Languages
SQL_EXTENSIONS: Set[str] = {".sql", ".psql", ".plsql", ".pgsql"}
GRAPHQL_EXTENSIONS: Set[str] = {".graphql", ".gql"}

# Mobile
DART_EXTENSIONS: Set[str] = {".dart"}
OBJECTIVE_C_EXTENSIONS: Set[str] = {".m", ".mm"}

# Functional
ELIXIR_EXTENSIONS: Set[str] = {".ex", ".exs"}
ERLANG_EXTENSIONS: Set[str] = {".erl", ".hrl"}
HASKELL_EXTENSIONS: Set[str] = {".hs", ".lhs"}
CLOJURE_EXTENSIONS: Set[str] = {".clj", ".cljs", ".cljc", ".edn"}
FSharp_EXTENSIONS: Set[str] = {".fs", ".fsi", ".fsx"}
LISP_EXTENSIONS: Set[str] = {".lisp", ".lsp", ".cl", ".fasl"}
SCHEME_EXTENSIONS: Set[str] = {".scm", ".ss"}
OCAML_EXTENSIONS: Set[str] = {".ml", ".mli"}

# Other
LUA_EXTENSIONS: Set[str] = {".lua"}
R_EXTENSIONS: Set[str] = {".r", ".R", ".rmd", ".Rmd"}
JULIA_EXTENSIONS: Set[str] = {".jl"}
NIM_EXTENSIONS: Set[str] = {".nim", ".nims"}
ZIG_EXTENSIONS: Set[str] = {".zig"}
V_EXTENSIONS: Set[str] = {".v"}
CRYSTAL_EXTENSIONS: Set[str] = {".cr"}
D_EXTENSIONS: Set[str] = {".d"}
FORTRAN_EXTENSIONS: Set[str] = {".f", ".f90", ".f95", ".f03", ".f08", ".for"}
COBOL_EXTENSIONS: Set[str] = {".cob", ".cbl", ".cobol"}
ASSEMBLY_EXTENSIONS: Set[str] = {".asm", ".s", ".S"}

# Combined: All code extensions
ALL_CODE_EXTENSIONS: Set[str] = (
    PYTHON_EXTENSIONS
    | JS_EXTENSIONS
    | TS_EXTENSIONS
    | VUE_EXTENSIONS
    | CSS_EXTENSIONS
    | HTML_EXTENSIONS
    | SVELTE_EXTENSIONS
    | ASTRO_EXTENSIONS
    | RUST_EXTENSIONS
    | GO_EXTENSIONS
    | JAVA_EXTENSIONS
    | KOTLIN_EXTENSIONS
    | SCALA_EXTENSIONS
    | CSHARP_EXTENSIONS
    | CPP_EXTENSIONS
    | SWIFT_EXTENSIONS
    | RUBY_EXTENSIONS
    | PHP_EXTENSIONS
    | PERL_EXTENSIONS
    | SHELL_EXTENSIONS
    | POWERSHELL_EXTENSIONS
    | BAT_EXTENSIONS
    | SQL_EXTENSIONS
    | GRAPHQL_EXTENSIONS
    | DART_EXTENSIONS
    | OBJECTIVE_C_EXTENSIONS
    | ELIXIR_EXTENSIONS
    | ERLANG_EXTENSIONS
    | HASKELL_EXTENSIONS
    | CLOJURE_EXTENSIONS
    | FSharp_EXTENSIONS
    | LISP_EXTENSIONS
    | SCHEME_EXTENSIONS
    | OCAML_EXTENSIONS
    | LUA_EXTENSIONS
    | R_EXTENSIONS
    | JULIA_EXTENSIONS
    | NIM_EXTENSIONS
    | ZIG_EXTENSIONS
    | V_EXTENSIONS
    | CRYSTAL_EXTENSIONS
    | D_EXTENSIONS
    | FORTRAN_EXTENSIONS
    | COBOL_EXTENSIONS
    | ASSEMBLY_EXTENSIONS
)

# =============================================================================
# Non-Code File Extensions
# =============================================================================

# Configuration files
CONFIG_EXTENSIONS: Set[str] = {
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".conf",
    ".cfg",
    ".env",
    ".properties",
    ".xml",
    ".plist",
    ".editorconfig",
    ".eslintrc",
    ".prettierrc",
    ".babelrc",
    ".npmrc",
    ".yarnrc",
}

# Documentation files
DOC_EXTENSIONS: Set[str] = {
    ".md",
    ".markdown",
    ".rst",
    ".txt",
    ".adoc",
    ".asciidoc",
    ".org",
    ".tex",
    ".latex",
    ".rtf",
    ".doc",
    ".docx",
    ".odt",
}

# Log files
LOG_EXTENSIONS: Set[str] = {
    ".log",
    ".log.1",
    ".log.2",
    ".log.gz",
    ".log.bak",
    ".logs",
    ".out",
    ".err",
}

# Data files
DATA_EXTENSIONS: Set[str] = {
    ".csv",
    ".tsv",
    ".parquet",
    ".avro",
    ".jsonl",
    ".ndjson",
    ".pickle",
    ".pkl",
    ".feather",
    ".hdf5",
    ".h5",
}

# Asset files (images, fonts, media)
ASSET_EXTENSIONS: Set[str] = {
    # Images
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".psd",
    ".ai",
    ".eps",
    # Fonts
    ".ttf",
    ".otf",
    ".woff",
    ".woff2",
    ".eot",
    # Audio/Video
    ".mp3",
    ".wav",
    ".ogg",
    ".mp4",
    ".webm",
    ".avi",
    ".mov",
    # Other
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".rar",
    ".7z",
}

# =============================================================================
# Directory Categories
# =============================================================================

# Directories to completely skip (no analysis value)
SKIP_DIRS: Set[str] = {"code-sources"} | {  # managed checkouts: each is scanned only as its own root
    "node_modules",
    ".git",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    ".venv",
    "venv",
    ".DS_Store",
    "temp",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".cache",
    ".parcel-cache",
    "coverage",
    ".nyc_output",
    "htmlcov",
    ".tox",
    ".idea",
    ".vscode",
    ".vs",
    "vendor",
    "external",  # #22157: vendored third-party test trees, not AutoBot code
    "bower_components",
    "target",  # Rust/Java build output
    "bin",
    "obj",  # .NET build output
    ".gradle",
    ".m2",  # Java build caches
    # #13602: git worktrees are near-complete copies of the repo. Measured on a
    # working checkout, 160,105 of 167,072 code files (96%) lived under these two
    # directories — every analytics walk was scanning the repo ~26 times over;
    # `.worktrees/` was documented as pruned but missing from this set.
    ".worktrees",
    "worktrees",  # .claude/worktrees — same content, different parent
}


def is_skipped_path(path: Path, root: Path) -> bool:
    """True if ``path`` lies inside a SKIP_DIRS directory *below* ``root``.

    The root-relative check is the whole point (#7128b, #13602). Testing
    ``SKIP_DIRS & set(path.parts)`` on an absolute path asks whether the skip
    name appears ANYWHERE in it — including in the root itself. So a scan whose
    root is `/repo/.worktrees/issue-X` classified every file under it as
    skippable and reported an empty codebase: not an error, not a log line, just
    zero results, which reads exactly like a clean repo.

    That trap is why `.worktrees` could not simply be added to SKIP_DIRS — CI and
    development both run from inside a worktree.

    A skip directory *nested* under the root is still skipped, which is the
    behaviour we actually want.
    """
    # Three tiers, because this runs once per GLOBBED path — 214k of them on
    # this repo, not the 6,967 surviving files. An earlier version of this
    # comment used the wrong denominator and understated the cost by ~30x.
    #
    # 1. Lexically inside a skip dir -> skipped. A symlink cannot change that,
    #    so no stat at all. 96% of paths land here.
    # 2. Lexically clean and not a symlink -> kept. glob/rglob do not recurse
    #    symlinked directories, so only a symlinked LEAF can escape, and
    #    is_symlink() is one lstat where resolve() is a full realpath walk.
    # 3. Anything else -> resolve and place it properly.
    #
    # Tuple slicing rather than relative_to(): same answer, and relative_to was
    # measured at ~28us of the ~29us total.
    root_parts = root.parts
    path_parts = path.parts
    if path_parts[: len(root_parts)] == root_parts:
        if set(path_parts[len(root_parts) :]) & SKIP_DIRS:
            # Already inside a skipped directory lexically. A symlink cannot
            # change that answer, so skip the lstat — and this is the hot case:
            # 96% of globbed paths on a working checkout land here.
            return True
        if not path.is_symlink():
            return False
    try:
        relative = path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        # A path that cannot be placed under the scan root is not in the scan.
        # Falling back to the absolute check here would consult SKIP_DIRS
        # against the ROOT's own ancestry — the precise bug this function exists
        # to remove — so it would reintroduce it on exactly the inputs that are
        # hardest to reason about (symlink escapes).
        return True
    return bool(set(relative.parts) & SKIP_DIRS)


# Directory-based categories (not skipped, but categorized)
BACKUP_DIRS: Set[str] = {"backup", "backups", "bak", ".backup"}
ARCHIVE_DIRS: Set[str] = {
    "archive",
    "archives",
    "archived",
    "old",
    "deprecated",
    "legacy",
}
LOG_DIRS: Set[str] = {"logs", "log"}
TEST_DIRS: Set[str] = {
    "tests",
    "test",
    "__tests__",
    "spec",
    "specs",
    "e2e",
    "integration",
}
DOC_DIRS: Set[str] = {"docs", "doc", "documentation", "wiki"}
ASSET_DIRS: Set[str] = {"assets", "static", "public", "media", "images", "img", "fonts"}

# =============================================================================
# Language Detection
# =============================================================================

# Map extensions to language names
EXTENSION_TO_LANGUAGE: Dict[str, str] = {
    # Python
    ".py": "python",
    ".pyw": "python",
    ".pyi": "python",
    ".pyx": "python",
    # JavaScript
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    # TypeScript
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescript",
    # Web
    ".vue": "vue",
    ".svelte": "svelte",
    ".astro": "astro",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".sass": "sass",
    ".less": "less",
    # Backend
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".h": "c",
    ".swift": "swift",
    ".rb": "ruby",
    ".php": "php",
    ".pl": "perl",
    # Shell
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "zsh",
    ".ps1": "powershell",
    # Data
    ".sql": "sql",
    ".graphql": "graphql",
    # Mobile
    ".dart": "dart",
    ".m": "objective-c",
    # Functional
    ".ex": "elixir",
    ".erl": "erlang",
    ".hs": "haskell",
    ".clj": "clojure",
    ".fs": "fsharp",
    ".ml": "ocaml",
    # Other
    ".lua": "lua",
    ".r": "r",
    ".jl": "julia",
    ".nim": "nim",
    ".zig": "zig",
    ".cr": "crystal",
    # Config
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".ini": "ini",
    # Docs
    ".md": "markdown",
    ".rst": "restructuredtext",
}


# =============================================================================
# Core Functions
# =============================================================================


def _get_category_by_directory(path_parts: Set[str]) -> str | None:
    """
    Determine file category based on directory path.

    Args:
        path_parts: Set of lowercased directory names in the file path

    Returns:
        Category string if matched, None otherwise. Issue #620.
    """
    if path_parts & BACKUP_DIRS:
        return FILE_CATEGORY_BACKUP
    if path_parts & ARCHIVE_DIRS:
        return FILE_CATEGORY_ARCHIVE
    if path_parts & LOG_DIRS:
        return FILE_CATEGORY_LOGS
    if path_parts & TEST_DIRS:
        return FILE_CATEGORY_TEST
    if path_parts & DOC_DIRS:
        return FILE_CATEGORY_DOCS
    if path_parts & ASSET_DIRS:
        return FILE_CATEGORY_ASSETS
    return None


def _get_category_by_extension(extension: str, filename: str) -> str:
    """
    Determine file category based on file extension.

    Args:
        extension: Lowercased file extension (e.g., ".py")
        filename: Lowercased filename

    Returns:
        Category string based on extension. Issue #620.
    """
    if extension in LOG_EXTENSIONS or filename.endswith(".log"):
        return FILE_CATEGORY_LOGS
    if extension in DOC_EXTENSIONS:
        return FILE_CATEGORY_DOCS
    if extension in CONFIG_EXTENSIONS:
        return FILE_CATEGORY_CONFIG
    if extension in DATA_EXTENSIONS:
        return FILE_CATEGORY_DATA
    if extension in ASSET_EXTENSIONS:
        return FILE_CATEGORY_ASSETS
    # Code extensions and unknown ones alike are code.
    return FILE_CATEGORY_CODE


def get_file_category(file_path: Path) -> str:
    """
    Determine the category of a file based on its path and extension.

    Categories: code, config, docs, logs, backup, archive, test, data, assets.

    Args:
        file_path: Path object for the file

    Returns:
        Category string for proper tracking and reporting. Issue #620.
    """
    path_parts = set(p.lower() for p in file_path.parts)
    extension = file_path.suffix.lower()
    filename = file_path.name.lower()

    # Directory first, then test-file names (#20493), then the extension
    return (
        _get_category_by_directory(path_parts)
        or (FILE_CATEGORY_TEST if is_test_filename(filename) else None)
        or _get_category_by_extension(extension, filename)
    )


def get_language(file_path: Path) -> str:
    """
    Detect the programming language of a file based on extension.

    Args:
        file_path: Path object for the file

    Returns:
        Language name string (e.g., "python", "javascript", "rust")
        Returns "unknown" if language cannot be determined.
    """
    extension = file_path.suffix.lower()
    return EXTENSION_TO_LANGUAGE.get(extension, "unknown")


def should_skip_directory(dir_name: str) -> bool:
    """
    Check if a directory should be completely skipped during analysis.

    Args:
        dir_name: Name of the directory

    Returns:
        True if directory should be skipped, False otherwise.
    """
    return dir_name.lower() in SKIP_DIRS or dir_name in SKIP_DIRS


def should_count_for_metrics(file_path: Path) -> bool:
    """
    Check if a file should be counted toward code metrics.

    Only code and config files count toward line metrics.
    Docs, logs, backups, archives are tracked but don't inflate code metrics.

    Args:
        file_path: Path object for the file

    Returns:
        True if file should count toward code metrics.
    """
    category = get_file_category(file_path)
    return category in (FILE_CATEGORY_CODE, FILE_CATEGORY_CONFIG, FILE_CATEGORY_TEST)


def is_code_file(file_path: Path) -> bool:
    """
    Check if a file is a source code file.

    Args:
        file_path: Path object for the file

    Returns:
        True if file is source code.
    """
    extension = file_path.suffix.lower()
    return extension in ALL_CODE_EXTENSIONS


def is_web_file(file_path: Path) -> bool:
    """
    Check if a file is a web-related file (HTML, CSS, JS, Vue, etc.).

    Args:
        file_path: Path object for the file

    Returns:
        True if file is web-related.
    """
    extension = file_path.suffix.lower()
    web_extensions = (
        JS_EXTENSIONS
        | TS_EXTENSIONS
        | VUE_EXTENSIONS
        | CSS_EXTENSIONS
        | HTML_EXTENSIONS
        | SVELTE_EXTENSIONS
        | ASTRO_EXTENSIONS
    )
    return extension in web_extensions


def get_category_info(category: str) -> Dict[str, any]:
    """
    Get display information for a file category.

    Issue #665: Refactored to use module-level _CATEGORY_INFO constant.

    Args:
        category: Category string

    Returns:
        Dict with emoji, title, description, and priority flag.
    """
    return _CATEGORY_INFO.get(category, _DEFAULT_CATEGORY_INFO)
