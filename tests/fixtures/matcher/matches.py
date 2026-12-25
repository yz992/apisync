import stripe as payments

payments.api_version = "2026-09-30.endive"


def update(subscription_id):
    payments.Subscription.modify(subscription_id, billing_cycle_anchor="now")
    payments.Subscription.resume(
        subscription_id,
        billing_cycle_anchor="unchanged",
    )


def dynamic(subscription_id, anchor):
    payments.Subscription.modify(subscription_id, billing_cycle_anchor=anchor)
    payments.Subscription.resume(subscription_id, billing_cycle_anchor=123)
