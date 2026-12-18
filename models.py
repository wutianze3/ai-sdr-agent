from typing import Literal
from pydantic import BaseModel, Field, field_validator

FIELDS = ('company_name','industry','area','contact_name','contact_title','phone','intent_level','intent_reason','demand_summary','mendian','shejishi','call_time','next_action','confidence_score','need_human_review')
FACT_FIELDS = ('company_name','industry','area','contact_name','contact_title','phone','demand_summary','mendian','shejishi','call_time','next_action')

class SQLLead(BaseModel):
    company_name: str = ''
    industry: str = ''
    area: str = ''
    contact_name: str = ''
    contact_title: str = ''
    phone: str = ''
    intent_level: Literal['high','medium','low'] = 'low'
    intent_reason: str = ''
    demand_summary: str = ''
    mendian: str = ''
    shejishi: str = ''
    call_time: str = ''
    next_action: str = ''
    confidence_score: float = Field(default=0, ge=0, le=1)
    need_human_review: bool = True

    @field_validator('company_name','industry','area','contact_name','contact_title','phone','intent_reason','demand_summary','mendian','shejishi','call_time','next_action', mode='before')
    @classmethod
    def string_or_blank(cls, value):
        return '' if value is None else str(value).strip()

class Evidence(BaseModel):
    quote: str = ''
    speaker: Literal['customer','sales','unknown'] = 'unknown'

class Extraction(BaseModel):
    fields: dict[str, str] = Field(default_factory=dict)
    evidence: dict[str, Evidence] = Field(default_factory=dict)
    company_raw: str = ''
    brand_name: str = ''
    legal_name: str = ''
    signals: dict[str, Evidence] = Field(default_factory=dict)
    rejection: Evidence = Field(default_factory=Evidence)

class Candidate(BaseModel):
    legal_name: str
    alias: str
    area: str = ''
    industry: str = ''
    source: str
    basis: str
