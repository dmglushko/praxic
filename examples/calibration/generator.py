"""Emit simulated estimates in integer units and the number of cases."""

import json

estimates = {"A": 102, "B": 201}
print(json.dumps({**estimates, "rows": len(estimates)}))
