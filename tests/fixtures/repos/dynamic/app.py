import stripe

stripe.Subscription.modify("sub", billing_cycle_anchor="now")
