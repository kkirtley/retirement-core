class CalculationInputError(ValueError):
    """A request cannot be calculated with the supported inputs or rules."""

    def __init__(
        self, code: str, message: str, *, year: int | None = None, source_ids: tuple[str, ...] = ()
    ) -> None:
        super().__init__(message)
        self.code = code
        self.year = year
        self.source_ids = source_ids
