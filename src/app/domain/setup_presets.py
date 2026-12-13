"""Suggested first accounts and categories offered by the setup assistant.

Codes are fixed and language-independent; names come from the translation
catalogue under `setup_preset_<key>`.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PresetAccount:
    key: str
    path: str
    liability: bool
    selected: bool

    def code(self, currency: str) -> str:
        root = "Liabilities" if self.liability else "Assets"
        return f"{root}:{self.path}:{currency}"


@dataclass(frozen=True)
class PresetCategory:
    key: str
    code: str
    selected: bool = True
    fee: bool = False

    @property
    def income(self) -> bool:
        return self.code.startswith("Income:")


PRESET_ACCOUNTS = (
    PresetAccount("cash", "Cash", liability=False, selected=True),
    PresetAccount("card", "Bank:Card", liability=False, selected=True),
    PresetAccount("credit_card", "Credit-Card", liability=True, selected=False),
)

PRESET_CATEGORIES = (
    PresetCategory("groceries", "Expenses:Groceries"),
    PresetCategory("eating_out", "Expenses:Eating-Out"),
    PresetCategory("transport", "Expenses:Transport"),
    PresetCategory("housing", "Expenses:Housing"),
    PresetCategory("utilities", "Expenses:Utilities"),
    PresetCategory("phone_internet", "Expenses:Phone-Internet"),
    PresetCategory("health", "Expenses:Health"),
    PresetCategory("clothing", "Expenses:Clothing"),
    PresetCategory("household", "Expenses:Household"),
    PresetCategory("personal_care", "Expenses:Personal-Care"),
    PresetCategory("entertainment", "Expenses:Entertainment"),
    PresetCategory("subscriptions", "Expenses:Subscriptions"),
    PresetCategory("education", "Expenses:Education"),
    PresetCategory("gifts_given", "Expenses:Gifts"),
    PresetCategory("bank_fees", "Expenses:Bank-Fees", fee=True),
    PresetCategory("other_spending", "Expenses:Other"),
    PresetCategory("car", "Expenses:Car", selected=False),
    PresetCategory("children", "Expenses:Children", selected=False),
    PresetCategory("pets", "Expenses:Pets", selected=False),
    PresetCategory("travel", "Expenses:Travel", selected=False),
    PresetCategory("salary", "Income:Salary"),
    PresetCategory("side_income", "Income:Side-Income"),
    PresetCategory("interest_cashback", "Income:Interest-Cashback"),
    PresetCategory("gifts_received", "Income:Gifts"),
    PresetCategory("other_income", "Income:Other", selected=False),
)

ACCOUNT_PRESETS = {preset.key: preset for preset in PRESET_ACCOUNTS}
CATEGORY_PRESETS = {preset.key: preset for preset in PRESET_CATEGORIES}


def preset_label_key(key: str) -> str:
    return f"setup_preset_{key}"
