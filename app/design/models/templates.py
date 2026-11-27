"""Study templates and batches (FASE 11.10).

A template is a snapshot of a study (nodes + edges, ids replaced by their order) with declared parameters and the
CAD face **slots** its conditions reference (with the source faces' signatures, for matching on another part). A
batch instantiates a template over several variants (geometry and / or parameter values) and runs each study."""
from sqlalchemy import Column, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.extensions import db
from app.models.base import BaseModel


class StudyTemplate(BaseModel):
    __tablename__ = 'study_templates'

    name             = Column(String(255), nullable=False)
    description      = Column(Text)
    kind             = Column(String(16), nullable=False, default='cad')      # cad | parametric
    source_graph_id  = Column(UUID(as_uuid=True), ForeignKey('design_graphs.id', ondelete='SET NULL'))
    project_id       = Column(UUID(as_uuid=True))
    body             = Column(JSONB, nullable=False)        # {nodes: [...], edges: [...], tier}
    parameters       = Column(JSONB, default=list)          # [{id 'n<i>:<path>', label, unit, default, range}]
    slots            = Column(JSONB, default=list)          # [{id, node, path, label, faces: [signature]}]
    meta             = Column(JSONB, default=dict)

    __table_args__ = (db.Index('ix_study_templates_source_graph_id', 'source_graph_id'),)


class StudyBatch(BaseModel):
    __tablename__ = 'study_batches'

    template_id = Column(UUID(as_uuid=True), ForeignKey('study_templates.id', ondelete='SET NULL'))
    name        = Column(String(255), nullable=False)
    status      = Column(String(16), nullable=False, default='running')   # running | done | failed
    items       = Column(JSONB, default=list)          # [{label, geometry_id, values, graph_id, run_id, status, …}]
    settings    = Column(JSONB, default=dict)

    __table_args__ = (db.Index('ix_study_batches_template_id', 'template_id'),)
