from pathlib import Path

from app.company_workflow import CompanySettings, CompanyWorkflow, ConfirmedIssue, ResumeForDelivery, UnconfirmedCompanyResult, complete_comment


class Store:
    def __init__(self): self.reserved = False; self.calls = []
    def reserve(self, application_id, reservation_id):
        self.calls.append(("reserve", application_id)); already = self.reserved; self.reserved = True; return not already
    def complete(self, application_id, issue): self.calls.append(("complete", application_id, issue.issue_id))
    def manual_review(self, application_id, reason): self.calls.append(("manual_review", application_id, reason))


class Gateway:
    def __init__(self, result=None): self.calls = []; self.result = result
    def create_and_attach(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.result, Exception): raise self.result
        return self.result or ConfirmedIssue("42", "http://company/secure/AttachFile!default.jspa?id=42")


def settings(send=False, test_application_id=""):
    return CompanySettings(True, send, "http://company/secure/CreateIssue.jspa", "10020", "202", "خیلی مهم", "اداری", "همه کاربران", test_application_id)


def resume():
    return ResumeForDelivery("123", "کارشناس منابع انسانی", {"firstName": "آوا", "lastName": "رضایی", "mobile": "0912"}, {"cvDetail": {"x": 1}, "email": "x@example.test"}, {"status": "MATCH_FOR_HR_REVIEW"}, Path(__file__))


def test_only_match_is_eligible_without_reserving():
    store, gateway = Store(), Gateway()
    assert CompanyWorkflow(settings(True), store, gateway).dispatch("UNCLEAR", resume()) == "skipped_non_match"
    assert store.calls == [] and gateway.calls == []


def test_default_closed_send_gate_has_no_side_effect():
    store, gateway = Store(), Gateway()
    assert CompanyWorkflow(settings(False), store, gateway).dispatch("MATCH_FOR_HR_REVIEW", resume()) == "ready_but_send_gate_closed"
    assert store.calls == [] and gateway.calls == []


def test_test_allowlist_skips_all_other_applications_without_reserving():
    store, gateway = Store(), Gateway()
    result = CompanyWorkflow(settings(True, "only-this-id"), store, gateway).dispatch("MATCH_FOR_HR_REVIEW", resume())
    assert result == "skipped_not_test_application"
    assert store.calls == [] and gateway.calls == []


def test_confirmed_issue_completes_after_reservation():
    store, gateway = Store(), Gateway()
    assert CompanyWorkflow(settings(True), store, gateway).dispatch("MATCH_FOR_HR_REVIEW", resume()) == "completed"
    assert [call[0] for call in store.calls] == ["reserve", "complete"]
    assert gateway.calls[0]["summary"] == "آوا رضایی - درخواست 123"


def test_ambiguous_result_becomes_manual_review_without_retry():
    store, gateway = Store(), Gateway(UnconfirmedCompanyResult())
    assert CompanyWorkflow(settings(True), store, gateway).dispatch("MATCH_FOR_HR_REVIEW", resume()) == "manual_review_unconfirmed_company_result"
    assert [call[0] for call in store.calls] == ["reserve", "manual_review"]
    assert CompanyWorkflow(settings(True), store, gateway).dispatch("MATCH_FOR_HR_REVIEW", resume()) == "already_reserved_or_delivered"
    assert len(gateway.calls) == 1


def test_comment_contains_full_raw_sources_only_in_memory():
    comment = complete_comment(resume(), "آوا رضایی", "0912")
    assert "GetApplicationDetails2 خام (کامل)" in comment
    assert '"email": "x@example.test"' in comment
