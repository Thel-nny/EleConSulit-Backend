"""Expose landlord-billing through a valid Python import name."""

from importlib import import_module

# The on-disk directory contains a hyphen, which Python import statements cannot use.
overdue = import_module(".landlord-billing.overdue", __package__)
billing_cycles = import_module(".landlord-billing.billing_cycles", __package__)
bill_issuing = import_module(".landlord-billing.bill_issuing", __package__)
bill_revision = import_module(".landlord-billing.bill_revision", __package__)
bill_export = import_module(".landlord-billing.bill_export", __package__)
payment_proofs = import_module(".landlord-billing.payment_proofs", __package__)
