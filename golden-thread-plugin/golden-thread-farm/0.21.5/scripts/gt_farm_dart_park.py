"""Pure helpers for choosing and parking DART work items."""


def pick_next(items, failures, max_family_failures=3):
    """Return the next runnable item and items that should be parked."""
    fallback = {
        "next": None,
        "parked": [],
        "why": "only parked or waiting items remain (parked=0, waiting=0)",
    }

    try:
        item_list = list(items)
        failure_list = list(failures)

        statuses = {}
        families = set()
        failure_counts = {}

        for item in item_list:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            family = item.get("family", item_id)
            statuses[item_id] = item.get("status")
            families.add(family)

        for failure in failure_list:
            if not isinstance(failure, dict):
                continue
            failure_id = failure.get("id")
            family = failure.get("family", failure_id)
            families.add(family)
            failure_counts[family] = failure_counts.get(family, 0) + 1

        try:
            stuck_families = {
                family
                for family in families
                if failure_counts.get(family, 0) >= max_family_failures
            }
        except Exception:
            stuck_families = {
                family
                for family in families
                if failure_counts.get(family, 0) >= 3
            }

        parked = []
        for item in item_list:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            family = item.get("family", item_id)
            status = item.get("status")
            if status == "parked" or (
                status == "pending" and family in stuck_families
            ):
                parked.append(item_id)

        for item in item_list:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            family = item.get("family", item_id)
            if item.get("status") != "pending" or family in stuck_families:
                continue

            after = item.get("after", [])
            try:
                runnable = all(
                    statuses.get(dependency) == "done" for dependency in after
                )
            except Exception:
                runnable = False

            if runnable:
                return {
                    "next": item_id,
                    "parked": parked,
                    "why": "runnable item available",
                }

        if all(
            isinstance(item, dict) and item.get("status") == "done"
            for item in item_list
        ):
            return {"next": None, "parked": parked, "why": "all done"}

        waiting = sum(
            1
            for item in item_list
            if isinstance(item, dict)
            and item.get("status") == "pending"
            and item.get("family", item.get("id")) not in stuck_families
        )
        return {
            "next": None,
            "parked": parked,
            "why": (
                "only parked or waiting items remain "
                f"(parked={len(parked)}, waiting={waiting})"
            ),
        }
    except Exception:
        return fallback
