import stripe


def unrelated(subscription_id, other):
    # stripe.Subscription.modify(subscription_id, billing_cycle_anchor="now")
    text = 'stripe.Subscription.resume(billing_cycle_anchor="now")'
    stripe.Customer.modify(subscription_id, billing_cycle_anchor="now")
    stripe.Subscription.modify(subscription_id, description=text)
    other.Subscription.resume(subscription_id, billing_cycle_anchor="now")
    stripe.Subscription.create(billing_cycle_anchor="now")
