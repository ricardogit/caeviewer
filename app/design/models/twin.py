"""Manufacturing digital twin (FASE 11.6): one row per uploaded scan of a real part.

The source file is content-addressed under DATA_DIR/twin/files/<sha[:2]>/<sha><ext>; the points (m) under
DATA_DIR/twin/<id>/points.npz. A GEOMETRY node references the scan by id (``as_built_scan_id``); the run hash uses
its ``sha256`` + ``units``. ``summary`` holds the last deviation measurement (alignment + per-face statistics)."""
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.extensions import db
from app.models.base import BaseModel


class TwinScan(BaseModel):
    __tablename__ = 'twin_scans'

    graph_id          = Column(UUID(as_uuid=True), ForeignKey('design_graphs.id', ondelete='SET NULL'))
    name              = Column(String(255), nullable=False)
    fmt               = Column(String(16))                    # stl | ply | xyz
    original_filename = Column(String(500))
    units             = Column(String(8), nullable=False, default='mm')
    sha256            = Column(String(64), nullable=False)
    size_bytes        = Column(BigInteger)
    n_points          = Column(Integer)
    bbox              = Column(JSONB)                         # [[x0, y0, z0], [x1, y1, z1]] m
    file_uri          = Column(String(1000), nullable=False)  # relative to DATA_DIR
    points_uri        = Column(String(1000), nullable=False)
    summary           = Column(JSONB, default=dict)

    __table_args__ = (
        db.Index('ix_twin_scans_graph_id', 'graph_id'),
        db.Index('ix_twin_scans_sha256', 'sha256'),
    )

    def to_dict(self):
        d = super().to_dict()
        d.pop('file_uri', None)
        d.pop('points_uri', None)
        return d
