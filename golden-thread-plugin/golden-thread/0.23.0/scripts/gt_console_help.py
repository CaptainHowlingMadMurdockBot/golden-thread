PAGES = {
    "overview": "overview",
    "dashboard": "dashboard",
    "claude": "console",
    "settings": "settings",
    "vault": "vault",
    "active": "active",
    "work": "work",
    "farm": "farming-engines",
    "lotr": "lotr-connections",
    "lotr-agents": "lotr-agents",
    "workflows": "workflows-list",
    "workflow-view": "workflow-view",
    "visualizations": "visualizations",
}


def fragment(page_id):
    if issubclass(type(page_id), str):
        entry = PAGES.get(str.__str__(page_id))
        if entry is not None:
            return "console:" + entry
    return "console"
