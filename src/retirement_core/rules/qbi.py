from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from retirement_core.domain.enums import FilingStatus
from retirement_core.rules.models import NonNegativeDecimal, RuleDataset, TaxRate


class QbiThreshold(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    threshold: NonNegativeDecimal
    phase_in_width: NonNegativeDecimal = Field(gt=0)


class QbiRuleValues(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    deduction_rate: TaxRate
    wage_limit_rate: TaxRate
    alternative_wage_rate: TaxRate
    property_limit_rate: TaxRate
    minimum_active_income: NonNegativeDecimal = Field(gt=0)
    minimum_deduction: NonNegativeDecimal
    filing_statuses: dict[FilingStatus, QbiThreshold]


class QbiRules(QbiRuleValues):
    tax_year: int
    dataset_id: str

    @classmethod
    def from_dataset(cls, dataset: RuleDataset) -> Self:
        if (
            dataset.dataset_type != "federal_qbi"
            or dataset.jurisdiction != "US-FED"
            or dataset.tax_year is None
        ):
            raise ValueError("Expected a US-FED federal_qbi dataset for an explicit tax year")
        values = QbiRuleValues.model_validate(dataset.values)
        return cls(tax_year=dataset.tax_year, dataset_id=dataset.dataset_id, **values.model_dump())

    def threshold_for(self, filing_status: FilingStatus) -> QbiThreshold:
        try:
            return self.filing_statuses[filing_status]
        except KeyError:
            raise ValueError(f"QBI rules do not support filing status {filing_status}") from None
