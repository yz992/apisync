"""Example only. Scanning this file never runs it."""

import stripe


def update_subscription(subscription_id):
    return stripe.Subscription.modify(
        subscription_id,
        billing_cycle_anchor="now",
    )
