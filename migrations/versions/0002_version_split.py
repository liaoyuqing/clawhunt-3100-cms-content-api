"""版本语义拆分：乐观锁号（lock_version）与已发布版本号（published_version）分离。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_version_split"
down_revision = "0001_content_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) site_page.version 改名 lock_version（每次成功写 +1，仅做并发控制）。
    op.alter_column("site_page", "version", new_column_name="lock_version")
    op.add_column("site_page", sa.Column("published_version", sa.Integer(), server_default="0", nullable=False))
    # 2) revision 增加 status：该表只收已发布快照，历史行与新建行都是 published。
    op.add_column("site_page_revision", sa.Column("status", sa.String(16), server_default="published", nullable=False))
    # 3) 历史 revision.version 是页面级单调号（含回滚/驳回推进），按发布顺序重编号为 1..n；
    #    先把旧号与新号的映射落到临时表，再整体取负写回，最后填新号，避免 (page_id, version) 唯一约束冲突。
    op.execute(
        "CREATE TEMP TABLE rev_map AS "
        "SELECT id, page_id, version AS old_version, "
        "row_number() OVER (PARTITION BY page_id ORDER BY published_at, created_at, id) AS new_version "
        "FROM site_page_revision"
    )
    op.execute("UPDATE site_page_revision SET version = -version")
    op.execute("UPDATE site_page_revision r SET version = m.new_version FROM rev_map m WHERE r.id = m.id")
    # 4) 回填 published_version = 该页最新已发布号；live_version 指针按旧号映射到新号。
    op.execute(
        "UPDATE site_page p SET published_version = COALESCE("
        "(SELECT max(m.new_version) FROM rev_map m WHERE m.page_id = p.id), 0)"
    )
    op.execute(
        "UPDATE site_page p SET live_version = m.new_version "
        "FROM rev_map m WHERE m.page_id = p.id AND m.old_version = p.live_version"
    )
    op.execute("DROP TABLE rev_map")


def downgrade() -> None:
    # 降级有损：恢复 version 列并去掉 published_version/status，revision 编号不再还原。
    op.drop_column("site_page_revision", "status")
    op.drop_column("site_page", "published_version")
    op.alter_column("site_page", "lock_version", new_column_name="version")
