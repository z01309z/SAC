from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass(frozen=True)
class FileEntry:
    path: Path
    name: str
    extension: str
    size: int
    modified_time: float
    created_time: float
    category: str


@dataclass
class DuplicateGroup:
    file_hash: str
    size: int
    files: List[FileEntry] = field(default_factory=list)

    @property
    def wasted_bytes(self) -> int:
        if len(self.files) <= 1:
            return 0
        return self.size * (len(self.files) - 1)


@dataclass
class MoveOperation:
    source: str
    destination: str
    size: int


@dataclass
class OrganizationBatch:
    batch_id: str
    timestamp: str
    root_dir: str
    strategy: str
    operations: List[MoveOperation] = field(default_factory=list)
    created_dirs: List[str] = field(default_factory=list)


@dataclass
class FolderInsights:
    top_category: Optional[str]
    top_category_share: float
    large_files: List[FileEntry]
    stale_files: List[FileEntry]
    temp_files: List[FileEntry]
    duplicate_group_count: int
    reclaimable_bytes: int
    empty_dir_count: int
    suggestions: List[str]


@dataclass
class FolderHealth:
    score: int
    grade: str
    notes: List[str]


@dataclass
class ScanReport:
    root_dir: Path
    total_files: int
    total_dirs: int
    total_size: int
    skipped_items: int
    duration_seconds: float
    files: List[FileEntry] = field(default_factory=list)
    category_counts: Dict[str, int] = field(default_factory=dict)
    category_sizes: Dict[str, int] = field(default_factory=dict)
    extension_counts: Dict[str, int] = field(default_factory=dict)
    empty_dirs: List[Path] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    largest_files: List[FileEntry] = field(default_factory=list)
    oldest_files: List[FileEntry] = field(default_factory=list)
    newest_files: List[FileEntry] = field(default_factory=list)
    duplicate_groups: Optional[List[DuplicateGroup]] = None
