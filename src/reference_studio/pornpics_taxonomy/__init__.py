"""PornPics tag index taxonomy — parse harvested links, classify slugs, write SQLite."""

from ..acts import CANONICAL_ACTS
from .album import AlbumUpsertResult, ensure_album_schema, upsert_external_album
from .classify import TagClassification, classify_tag
from .gallery import ParsedGallery, ParsedPerformer, parse_gallery_html
from .gold import GoldSyncResult, sync_gold_roster
from .parse import ParsedTag, load_index, parse_tags
from .store import TaxonomyBuildResult, build_from_index, export_summary_json

__all__ = [
    "AlbumUpsertResult",
    "CANONICAL_ACTS",
    "ParsedGallery",
    "ParsedPerformer",
    "ParsedTag",
    "TagClassification",
    "TaxonomyBuildResult",
    "GoldSyncResult",
    "build_from_index",
    "ensure_album_schema",
    "sync_gold_roster",
    "classify_tag",
    "export_summary_json",
    "load_index",
    "parse_gallery_html",
    "parse_tags",
    "upsert_external_album",
]
