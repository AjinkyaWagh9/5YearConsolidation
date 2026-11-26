import json
from finance_suite.five_year_high import db
def print_instrument_types():
    # If the user is logged in, their DB has instruments. 
    # But wait, db.py instrument_map doesn't save instrument_type.
    # Let's check if the user has an active Kite session to pull from?
    # No need, we can just look at kiteconnect docs or run a snippet if they have an active token.
    pass
