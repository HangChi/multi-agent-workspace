"""046: Agent Skills (SKILL.md), persistent sandbox sessions & OpenAPI toolsets.

- agents: add sandbox_persistent boolean column (default false)
- tables: create agent_skills, openapi_toolsets
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0041_skills_sandbox_session_openapi"
down_revision: str | Sequence[str] | None = "0040_evals_timetravel_and_tracing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column(
            "sandbox_persistent",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )
    op.add_column(
        "agent_templates",
        sa.Column(
            "sandbox_persistent",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )

    op.create_table(
        "agent_skills",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column(
            "visibility", sa.String(16), nullable=False, server_default="private"
        ),
        sa.Column("skill_md", sa.Text(), nullable=False),
        sa.Column("scripts_json", sa.JSON(), nullable=False),
        sa.Column("references_json", sa.JSON(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("owner_id", "slug", name="uq_agent_skills_owner_slug"),
        sa.CheckConstraint(
            "visibility IN ('private', 'team')", name="ck_agent_skills_visibility"
        ),
    )
    op.create_index(
        "ix_agent_skills_owner_created", "agent_skills", ["owner_id", "created_at"]
    )
    op.create_index(
        "ix_agent_skills_visibility_enabled",
        "agent_skills",
        ["visibility", "enabled"],
    )

    op.create_table(
        "openapi_toolsets",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("spec_json", sa.JSON(), nullable=False),
        sa.Column("operations_json", sa.JSON(), nullable=False),
        sa.Column("auth_type", sa.String(20), nullable=False, server_default="none"),
        sa.Column("auth_header", sa.String(64), nullable=True),
        sa.Column("credential_ciphertext", sa.Text(), nullable=True),
        sa.Column("credential_key_version", sa.String(16), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("owner_id", "slug", name="uq_openapi_toolsets_owner_slug"),
        sa.CheckConstraint(
            "auth_type IN ('none', 'bearer', 'api_key', 'basic')",
            name="ck_openapi_toolsets_auth_type",
        ),
    )
    op.create_index(
        "ix_openapi_toolsets_owner_created",
        "openapi_toolsets",
        ["owner_id", "created_at"],
    )

    # 046：将内置 browser_action 注册到 tools 表（tool_service 与 CATALOG 求交集，缺行会被拒）
    op.execute(
        """
        INSERT INTO tools (name, description, schema, enabled)
        VALUES (
            'browser_action',
            '在隔离 Playwright 浏览器沙箱中执行网页导航、点击、填表、提取正文与截图',
            '{"type": "object"}'::json,
            true
        )
        ON CONFLICT (name) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM tools WHERE name = 'browser_action';")
    op.drop_index("ix_openapi_toolsets_owner_created", table_name="openapi_toolsets")
    op.drop_table("openapi_toolsets")
    op.drop_index("ix_agent_skills_visibility_enabled", table_name="agent_skills")
    op.drop_index("ix_agent_skills_owner_created", table_name="agent_skills")
    op.drop_table("agent_skills")
    op.drop_column("agent_templates", "sandbox_persistent")
    op.drop_column("agents", "sandbox_persistent")
