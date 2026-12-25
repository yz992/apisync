import os

import stripe

stripe.api_version = os.getenv("STRIPE_API_VERSION")
