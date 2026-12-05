from app.classifier import classify_rules


def test_rules_classifies_accounting():
    result = classify_rules("حسابدار ارشد، مسلط به امور مالی و خزانه", ["مالی و حسابداری", "سایر"])
    assert result.label == "مالی و حسابداری"


def test_rules_falls_back_to_other():
    result = classify_rules("متن بدون نشانه تخصصی", ["نرم‌افزار", "سایر"])
    assert result.label == "سایر"
