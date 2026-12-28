import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.actions import ActionStatus, ActionType, AuditAction
from app.core.chat import ConversationStatus, Evidence, Language, MessageStatus, Sender
from app.core.documents import MAX_UPLOAD_BYTES, DocumentKind, DocumentStatus
from app.core.order_status import OrderStatus
from app.core.roles import Role
from app.core.tickets import (
    SuggestionStatus,
    TicketCategory,
    TicketPriority,
    TicketReason,
    TicketStatus,
)
from app.core.widget import MAX_ALLOWED_ORIGINS
from app.db.base import Base
from app.llm.embeddings import EMBEDDING_DIMENSION


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(
            f"cardinality(widget_allowed_origins) <= {MAX_ALLOWED_ORIGINS}",
            name="ck_tenants_widget_allowed_origins",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # Public: it's in the store's page source. It only lets guests ask policy questions.
    widget_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # Sites allowed to show the widget (CSP frame-ancestors). Empty: nowhere.
    widget_allowed_origins: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    users: Mapped[list["User"]] = relationship(back_populates="tenant")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),
        CheckConstraint("role IN ('customer', 'agent', 'admin')", name="ck_users_role"),
        CheckConstraint("email = lower(email)", name="ck_users_email_lower"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tenant: Mapped[Tenant] = relationship(back_populates="users")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_refresh_tokens_tenant_user",
        ),
        Index("ix_refresh_tokens_tenant_family", "tenant_id", "family_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("refresh_tokens.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_products_tenant_id_id"),
        UniqueConstraint("tenant_id", "sku", name="uq_products_tenant_sku"),
        CheckConstraint("price_paise >= 0", name="ck_products_price_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    image_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)

    variants: Mapped[list["ProductVariant"]] = relationship(
        back_populates="product",
        order_by="ProductVariant.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ProductVariant(Base):
    __tablename__ = "product_variants"
    __table_args__ = (
        UniqueConstraint("product_id", "size", "colour", name="uq_variant_product_size_colour"),
        UniqueConstraint("tenant_id", "id", name="uq_product_variants_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            ondelete="CASCADE",
            name="fk_product_variants_tenant_product",
        ),
        CheckConstraint("stock >= 0", name="ck_product_variants_stock_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    size: Mapped[str] = mapped_column(String(32), nullable=False)
    colour: Mapped[str] = mapped_column(String(64), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    product: Mapped[Product] = relationship(back_populates="variants")


ORDER_STATUSES_SQL = ", ".join(f"'{status.value}'" for status in OrderStatus)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_orders_tenant_id_id"),
        UniqueConstraint("tenant_id", "order_number", name="uq_orders_tenant_order_number"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_orders_tenant_customer",
        ),
        CheckConstraint(f"status IN ({ORDER_STATUSES_SQL})", name="ck_orders_status"),
        CheckConstraint("total_paise >= 0", name="ck_orders_total_non_negative"),
        CheckConstraint(
            "status <> 'delivered' OR delivered_at IS NOT NULL", name="ck_orders_delivered_at"
        ),
        CheckConstraint(
            "status <> 'cancelled' OR cancelled_at IS NOT NULL", name="ck_orders_cancelled_at"
        ),
        Index("ix_orders_tenant_customer_placed", "tenant_id", "customer_id", "placed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    order_number: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    total_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    packed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    out_for_delivery_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        order_by="OrderItem.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_order_items_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["orders.tenant_id", "orders.id"],
            ondelete="CASCADE",
            name="fk_order_items_tenant_order",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "variant_id"],
            ["product_variants.tenant_id", "product_variants.id"],
            ondelete="RESTRICT",
            name="fk_order_items_tenant_variant",
        ),
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint("price_paise >= 0", name="ck_order_items_price_non_negative"),
        Index("ix_order_items_tenant_variant", "tenant_id", "variant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    variant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    order: Mapped[Order] = relationship(back_populates="items")
    variant: Mapped[ProductVariant] = relationship(viewonly=True)


def _sql_values(values: type[StrEnum]) -> str:
    return ", ".join(f"'{value.value}'" for value in values)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id_id"),
        UniqueConstraint("tenant_id", "content_hash", name="uq_documents_tenant_content_hash"),
        CheckConstraint(f"status IN ({_sql_values(DocumentStatus)})", name="ck_documents_status"),
        CheckConstraint(f"kind IN ({_sql_values(DocumentKind)})", name="ck_documents_kind"),
        CheckConstraint(
            f"size_bytes > 0 AND size_bytes <= {MAX_UPLOAD_BYTES}", name="ck_documents_size"
        ),
        CheckConstraint("attempts >= 0 AND chunk_count >= 0", name="ck_documents_counters"),
        Index("ix_documents_tenant_created", "tenant_id", "created_at"),
    )
    # Fetch server-set timestamps with RETURNING, so async code never lazy-loads them.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DocumentStatus.QUEUED.value
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="document",
        order_by="Chunk.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_chunks_tenant_document",
        ),
        UniqueConstraint("document_id", "position", name="uq_chunks_document_position"),
        CheckConstraint("token_count > 0", name="ck_chunks_token_count_positive"),
        Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
        # No ANN (HNSW) index on purpose: one index shared by all tenants loses recall when
        # results are filtered by tenant, and degrades badly on repetitive uploads. Exact
        # search over one tenant's chunks is fast at this scale (see README).
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    heading: Mapped[str | None] = mapped_column(Text, nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSION), nullable=False)
    # 'simple' lowercases and splits words without stemming or stop words, so it treats
    # English, Hindi and Hinglish text alike.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple'::regconfig, content)", persisted=True)
    )

    document: Mapped[Document] = relationship(back_populates="chunks")


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_conversations_tenant_customer",
        ),
        CheckConstraint(
            f"status IN ({_sql_values(ConversationStatus)})", name="ck_conversations_status"
        ),
        CheckConstraint(
            "status <> 'handoff_requested' OR handoff_requested_at IS NOT NULL",
            name="ck_conversations_handoff_requested_at",
        ),
        # Exactly one owner: a signed-in customer, or a widget guest.
        CheckConstraint(
            "(customer_id IS NULL) <> (guest_id IS NULL)", name="ck_conversations_owner"
        ),
        # Guests can't ask for a person, so their conversations never wait for one.
        CheckConstraint(
            "guest_id IS NULL OR status = 'open'", name="ck_conversations_guest_status"
        ),
        Index("ix_conversations_tenant_customer_updated", "tenant_id", "customer_id", "updated_at"),
        Index("ix_conversations_tenant_guest_updated", "tenant_id", "guest_id", "updated_at"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    # A widget visitor who isn't signed in (the id from their guest session token).
    guest_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ConversationStatus.OPEN.value,
        server_default=ConversationStatus.OPEN.value,
    )
    handoff_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        order_by="Message.created_at",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_messages_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_tenant_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "author_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL (author_id)",
            name="fk_messages_tenant_author",
        ),
        CheckConstraint(f"sender IN ({_sql_values(Sender)})", name="ck_messages_sender"),
        # Null for an agent's message only once that agent's account is deleted.
        CheckConstraint("sender = 'agent' OR author_id IS NULL", name="ck_messages_author"),
        CheckConstraint(f"status IN ({_sql_values(MessageStatus)})", name="ck_messages_status"),
        CheckConstraint(
            f"evidence IS NULL OR evidence IN ({_sql_values(Evidence)})",
            name="ck_messages_evidence",
        ),
        CheckConstraint(
            f"language IS NULL OR language IN ({_sql_values(Language)})",
            name="ck_messages_language",
        ),
        CheckConstraint(
            "sender = 'assistant' OR (status = 'complete' AND evidence IS NULL "
            "AND sources IS NULL AND tool_calls IS NULL)",
            name="ck_messages_customer_fields",
        ),
        CheckConstraint(
            "proposal IS NULL OR (sender = 'assistant' AND status = 'complete')",
            name="ck_messages_proposal",
        ),
        Index(
            "ix_messages_tenant_conversation_created", "tenant_id", "conversation_id", "created_at"
        ),
        # Questions per day on the admin dashboard.
        Index(
            "ix_messages_tenant_questions_created",
            "tenant_id",
            "created_at",
            postgresql_where=text("sender = 'customer'"),
        ),
    )
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    sender: Mapped[str] = mapped_column(String(32), nullable=False)
    # The agent who sent an agent message.
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MessageStatus.COMPLETE.value,
        server_default=MessageStatus.COMPLETE.value,
    )
    evidence: Mapped[str | None] = mapped_column(String(16), nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sources: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    # Tool calls made for this reply: name, outcome and validated arguments, not results.
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    # A return or exchange the customer can confirm, built by code from the database
    # after an eligibility check. Confirming re-reads everything; nothing here is trusted.
    proposal: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    # clock_timestamp, not now(): two messages written in one transaction must still sort.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    feedback: Mapped["Feedback | None"] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True
    )


class Ticket(Base):
    """A conversation that needs a person.

    At most one open ticket per conversation (a partial unique index). Every change an
    agent makes is a compare-and-set on ``version``, so two agents can't overwrite each
    other. The suggested reply is only a draft: nothing reaches the customer until an
    agent sends a reply.
    """

    __tablename__ = "tickets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_tickets_tenant_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assigned_to"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL (assigned_to)",
            name="fk_tickets_tenant_assignee",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "resolved_by"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL (resolved_by)",
            name="fk_tickets_tenant_resolver",
        ),
        CheckConstraint(f"status IN ({_sql_values(TicketStatus)})", name="ck_tickets_status"),
        CheckConstraint(f"priority IN ({_sql_values(TicketPriority)})", name="ck_tickets_priority"),
        CheckConstraint(f"category IN ({_sql_values(TicketCategory)})", name="ck_tickets_category"),
        CheckConstraint(f"reason IN ({_sql_values(TicketReason)})", name="ck_tickets_reason"),
        CheckConstraint(
            f"suggestion_status IN ({_sql_values(SuggestionStatus)})",
            name="ck_tickets_suggestion_status",
        ),
        CheckConstraint(
            "(status = 'resolved') = (resolved_at IS NOT NULL)", name="ck_tickets_resolved_at"
        ),
        CheckConstraint("version >= 1", name="ck_tickets_version_positive"),
        Index(
            "uq_tickets_one_open_per_conversation",
            "tenant_id",
            "conversation_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_tickets_tenant_status_created", "tenant_id", "status", "created_at"),
        Index("ix_tickets_tenant_conversation", "tenant_id", "conversation_id"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=TicketStatus.OPEN.value)
    priority: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TicketPriority.NORMAL.value
    )
    category: Mapped[str] = mapped_column(
        String(64), nullable=False, default=TicketCategory.OTHER.value
    )
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    suggested_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggestion_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SuggestionStatus.NONE.value
    )
    suggestion_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Last time an agent replied from this ticket.
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class ActionRequest(Base):
    """A customer's confirmed request to return or exchange one order item.

    Created only when the customer confirms a proposal, never by the LLM. At most one
    active (pending or approved) request per order item, enforced by a partial unique
    index. ``requested_at`` is what the return window is judged against, so a request made
    in time stays eligible however long it waits for an agent.
    """

    __tablename__ = "action_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_action_requests_tenant_id_id"),
        # A repeated Confirm (double click, retry) carries the same key and finds this row.
        UniqueConstraint(
            "tenant_id", "requested_by", "idempotency_key", name="uq_action_requests_idempotency"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_item_id"],
            ["order_items.tenant_id", "order_items.id"],
            ondelete="CASCADE",
            name="fk_action_requests_tenant_order_item",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_action_requests_tenant_requester",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "decided_by"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL (decided_by)",
            name="fk_action_requests_tenant_decider",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "new_variant_id"],
            ["product_variants.tenant_id", "product_variants.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_new_variant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_action_requests_tenant_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["messages.tenant_id", "messages.id"],
            ondelete="SET NULL (message_id)",
            name="fk_action_requests_tenant_message",
        ),
        CheckConstraint(f"type IN ({_sql_values(ActionType)})", name="ck_action_requests_type"),
        CheckConstraint(
            f"status IN ({_sql_values(ActionStatus)})", name="ck_action_requests_status"
        ),
        CheckConstraint("quantity > 0", name="ck_action_requests_quantity_positive"),
        CheckConstraint(
            "(type = 'exchange') = (new_variant_id IS NOT NULL)",
            name="ck_action_requests_exchange_size",
        ),
        CheckConstraint(
            "(type = 'return') = (refund_paise IS NOT NULL) "
            "AND (refund_paise IS NULL OR refund_paise >= 0)",
            name="ck_action_requests_refund",
        ),
        CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name="ck_action_requests_decided_at"
        ),
        CheckConstraint(
            "decision_note IS NULL OR status = 'rejected'", name="ck_action_requests_note"
        ),
        Index(
            "uq_action_requests_one_active_per_item",
            "tenant_id",
            "order_item_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'approved')"),
        ),
        Index("ix_action_requests_tenant_status_requested", "tenant_id", "status", "requested_at"),
        Index("ix_action_requests_tenant_conversation", "tenant_id", "conversation_id"),
        Index("ix_action_requests_tenant_message", "tenant_id", "message_id"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    requested_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # The chat the proposal was made in, and the assistant message that carried it.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ActionStatus.PENDING.value
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    # Exchanges only: the size the customer gets instead.
    new_variant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Returns only: the simulated refund, fixed from the order line when requested.
    refund_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Optional reason an agent gives for a rejection; shown to the customer.
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLog(Base):
    """Append-only record of every state change to an action request."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL (actor_id)",
            name="fk_audit_logs_tenant_actor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "action_request_id"],
            ["action_requests.tenant_id", "action_requests.id"],
            ondelete="SET NULL (action_request_id)",
            name="fk_audit_logs_tenant_action_request",
        ),
        CheckConstraint(f"action IN ({_sql_values(AuditAction)})", name="ck_audit_logs_action"),
        CheckConstraint(f"actor_role IN ({_sql_values(Role)})", name="ck_audit_logs_actor_role"),
        Index("ix_audit_logs_tenant_action_request", "tenant_id", "action_request_id"),
        Index("ix_audit_logs_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Null only once the actor's account is deleted; their role at the time is kept.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    action_request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


LLM_USAGE_STATUSES = ("ok", "stopped", "failed")


class LlmUsageKind(StrEnum):
    CHAT_REPLY = "chat_reply"
    TICKET_SUGGESTION = "ticket_suggestion"


class LlmUsage(Base):
    """One row per assistant reply or ticket suggestion that called an LLM, kept for cost
    and speed metrics.

    Deleting the conversation or message only clears the link, so totals stay correct.
    """

    __tablename__ = "llm_usage"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_llm_usage_tenant_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["messages.tenant_id", "messages.id"],
            ondelete="SET NULL (message_id)",
            name="fk_llm_usage_tenant_message",
        ),
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND tokens >= 0 "
            "AND latency_ms >= 0 AND attempts >= 1",
            name="ck_llm_usage_counters",
        ),
        CheckConstraint(
            "status IN ({})".format(", ".join(f"'{s}'" for s in LLM_USAGE_STATUSES)),
            name="ck_llm_usage_status",
        ),
        CheckConstraint(f"kind IN ({_sql_values(LlmUsageKind)})", name="ck_llm_usage_kind"),
        CheckConstraint("NOT guest OR kind = 'chat_reply'", name="ck_llm_usage_guest_chat_reply"),
        Index("ix_llm_usage_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=LlmUsageKind.CHAT_REPLY.value,
        server_default=LlmUsageKind.CHAT_REPLY.value,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # False when the provider sent no usage (e.g. the customer stopped the reply) and the
    # counts are estimates.
    usage_reported: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_token_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    used_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # A reply to a widget guest. Kept here so totals survive the conversation's deletion.
    guest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["messages.tenant_id", "messages.id"],
            ondelete="CASCADE",
            name="fk_feedback_tenant_message",
        ),
        UniqueConstraint("tenant_id", "message_id", name="uq_feedback_tenant_message"),
        CheckConstraint("rating IN (-1, 1)", name="ck_feedback_rating"),
        Index("ix_feedback_tenant_updated", "tenant_id", "updated_at"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    message: Mapped[Message] = relationship(back_populates="feedback")
