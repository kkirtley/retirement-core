"""Synthetic examples shared by the plan validation and projection routes."""

SYNTHETIC_PLAN = {
    "household_name": "Example Household",
    "filing_status": "married_filing_jointly",
    "start_date": "2026-01-01",
    "end_date": "2026-12-31",
    "people": [{"id": "example", "name": "Example Person", "date_of_birth": "1965-01-01"}],
    "accounts": [
        {
            "id": "cash",
            "owner_id": "example",
            "account_type": "cash",
            "starting_balance": "1000.00",
        }
    ],
}
