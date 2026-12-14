"""Database schema (SQLAlchemy Core) and engine.

Relationships: comment -> post -> campaign -> product.

Rule shared with the cleaner (tests/test_schema_contract.py checks it):
- a record's own ID is the only required value;
- a link to a parent is never a reason to drop a row: *_ref holds what the file
  said, the *_id foreign key stays NULL until that parent exists (e.g. orphan
  comments whose post is missing are kept and re-linked later);
- every other value may be NULL (unknown), and each NULL is logged as a data issue.
"""

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    false,
    func,
)

from pipeline.labels import load_labels

# Where a side-effect flag came from (set by the pipeline's own logic).
FLAG_SOURCES = ("llm", "safety_net", "failsafe", "rule")

metadata = MetaData()


def _in(column: str, values) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


_labels = load_labels()

deliveries = Table(
    "deliveries",
    metadata,
    Column("delivery_id", Integer, primary_key=True, autoincrement=True),
    Column("name", String, nullable=False, unique=True),  # folder name, e.g. delivery_1
    Column("path", Text, nullable=False),
    Column("checksum", String, nullable=False),  # of all CSV files: detects a changed folder
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    Column("summary", JSON),  # new / changed / unchanged / orphans / ... counts
)

products = Table(
    "products",
    metadata,
    Column("product_id", String, primary_key=True),
    Column("name", String),
    Column("category", String),
    Column("form", String),
    Column("active_ingredient_raw", String),  # e.g. "Diphenhydramine HCl 50 mg"
    Column("ingredient", String),  # normalised for openFDA, e.g. "diphenhydramine"
    Column("launch_date", Date),
)

campaigns = Table(
    "campaigns",
    metadata,
    Column("campaign_id", String, primary_key=True),
    Column("product_ref", String),  # product id as written in the file (normalised)
    Column("product_id", String, ForeignKey("products.product_id")),  # NULL = product unknown
    Column("name", String),
    Column("start_date", Date),
    Column("end_date", Date),
    Column("budget_eur", Integer),
    Column("target_age_min", Integer),
    Column("target_age_max", Integer),
)

posts = Table(
    "posts",
    metadata,
    Column("post_id", String, primary_key=True),
    Column("campaign_ref", String),  # campaign id as written in the file (normalised)
    Column("campaign_id", String, ForeignKey("campaigns.campaign_id")),  # NULL = campaign unknown
    Column("platform", String),
    Column("published_at", DateTime(timezone=True)),
    Column("impressions", Integer),  # NULL when missing in the export
    Column("likes", Integer),
)

comments = Table(
    "comments",
    metadata,
    Column("comment_id", String, primary_key=True),
    Column("post_ref", String),  # post id as written in the file (normalised)
    Column("post_id", String, ForeignKey("posts.post_id")),  # NULL = orphan
    Column("author_handle", String),
    Column("created_at", DateTime(timezone=True)),
    Column("edited_at", DateTime(timezone=True)),
    Column("text_raw", Text),  # exactly as delivered
    Column("text_clean", Text),  # NULL for empty/placeholder text
    Column("text_hash", String, nullable=False),  # fingerprint of text_clean
    Column("likes", Integer),
    Column("first_delivery_id", Integer, ForeignKey("deliveries.delivery_id"), nullable=False),
    Column("last_delivery_id", Integer, ForeignKey("deliveries.delivery_id"), nullable=False),
)

comment_revisions = Table(
    "comment_revisions",
    metadata,
    # Audit trail: the text a reviewer may already have seen never disappears silently.
    Column("revision_id", Integer, primary_key=True, autoincrement=True),
    Column("comment_id", String, ForeignKey("comments.comment_id"), nullable=False, index=True),
    Column("text_clean", Text),
    Column("text_hash", String, nullable=False),
    Column("edited_at", DateTime(timezone=True)),
    Column("delivery_id", Integer, ForeignKey("deliveries.delivery_id"), nullable=False),
    Column("replaced_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # The verdict on THIS text. classifications only holds the current text's verdict,
    # so without this a later result would erase that the old text was flagged.
    Column("was_flagged", Boolean, nullable=False, server_default=false()),
    # Each version of a comment is stored once, so re-running a delivery adds nothing.
    UniqueConstraint("comment_id", "text_hash", name="uq_revision_version"),
)

classifications = Table(
    "classifications",
    metadata,
    Column("comment_id", String, ForeignKey("comments.comment_id"), primary_key=True),
    Column("text_hash", String, nullable=False),  # which text version was classified
    Column("topic", String, nullable=False),
    Column("sentiment", String, nullable=False),
    Column("side_effect_flag", Boolean, nullable=False),
    Column("reason", Text, nullable=False),
    Column("flag_source", String, nullable=False),
    Column("side_effect_terms", JSON),  # English terms, e.g. ["dry mouth"]
    Column("model", String, nullable=False),
    Column("prompt_version", String, nullable=False),
    Column("classified_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(_in("topic", _labels.topics), name="ck_topic"),
    CheckConstraint(_in("sentiment", _labels.sentiments), name="ck_sentiment"),
    CheckConstraint(_in("flag_source", FLAG_SOURCES), name="ck_flag_source"),
    # The brief's rule: a possible side effect means topic = side_effect.
    CheckConstraint(
        "side_effect_flag = (topic = 'side_effect')", name="ck_flag_matches_topic"
    ),
)

fda_reactions = Table(
    "fda_reactions",
    metadata,
    Column("product_id", String, ForeignKey("products.product_id"), primary_key=True),
    Column("term", String, primary_key=True),  # MedDRA preferred term, e.g. "SOMNOLENCE"
    Column("count", Integer, nullable=False),
    Column("rank", Integer, nullable=False),
    Column("ingredient", String, nullable=False),
    Column("query_url", Text, nullable=False),  # so anyone can reproduce the number
    Column("fetched_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

data_issues = Table(
    "data_issues",
    metadata,
    # The cleaning log: every problem found and what was done about it.
    Column("issue_id", Integer, primary_key=True, autoincrement=True),
    Column("delivery_id", Integer, ForeignKey("deliveries.delivery_id"), nullable=False, index=True),
    Column("table_name", String, nullable=False),
    Column("record_id", String),
    Column("column_name", String),
    Column("issue_type", String, nullable=False),
    Column("raw_value", Text),
    Column("action", Text, nullable=False),
)


def get_engine(database_url: str) -> Engine:
    return create_engine(database_url)


def init_db(engine: Engine) -> None:
    """Create any missing tables. Safe to run every time."""
    metadata.create_all(engine)
