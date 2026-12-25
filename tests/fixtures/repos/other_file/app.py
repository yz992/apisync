import stripe

raise RuntimeError("fixture must never run")
stripe.Subscription.modify("sub", billing_cycle_anchor="now")
