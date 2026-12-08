from decimal import Decimal
from typing import Annotated

from pydantic import PlainSerializer

# Decimal sent as a plain fixed-point string ("0.0000000000", never "0E-10"), so clients can
# display it exactly without float conversion.
Money = Annotated[
    Decimal, PlainSerializer(lambda value: format(value, "f"), return_type=str, when_used="json")
]
