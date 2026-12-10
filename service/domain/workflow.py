"""Expose publication, integrity checking, and contextual reading-room actions."""
from . import intake, locator, projection, scout, semantics, verify


def configure(db):
    intake.setup(db)
    projection.setup(db)
    verify.setup(db)
    locator.setup(db)
    scout.setup(db)


ACTIONS = {
    'stage-tree-protection-drawings': intake.stage,
    'publish-tree-protection-index': projection.project,
    'check-tree-work-buffer': locator.search,
    'check-tree-perimeter-coverage': verify.run,
    'record-tree-work-query': locator.keep,
    'show-tree-corridor-evidence': semantics.corridor_evidence,
    'preview-work-offset-clearance': semantics.offset_clearance,
    'source-rejections': intake.rejection_report,
    'read-source-line': intake.line_at,
    'delivery-manifest': intake.manifest,
    'restore-publication': projection.restore,
    'preview-source-correction': projection.preview,
    'publication-omissions': projection.omissions,
    'source-history': projection.timeline,
    'publication-coverage': projection.coverage_by_edition,
    'browse-source-scope': locator.browse,
    'read-reading-trace': locator.trace_details,
    'replay-reading-trace': locator.replay,
    'review-reading-trace': locator.review,
    'compare-lookup-window': locator.lookup_window,
    'open-reading-traces': locator.open_traces,
    'read-integrity-report': verify.inspect,
    'compare-integrity-reports': verify.compare,
    'list-integrity-reports': verify.listings,
    'open-repair-case': verify.open_case,
    'resolve-repair-case': verify.finish_case,
    'track-recurring-findings': verify.recurring_issues,
    'register-scout-network': scout.register_network,
    'register-scout-regimes': scout.register_regimes,
    'describe-scout-network': scout.describe_network,
    'open-scout-order': scout.open_order,
    'read-scout-order': scout.read_order,
    'submit-scout-ticket': scout.submit_ticket,
    'read-scout-ticket': scout.read_ticket,
    'correct-scout-order': scout.correct_order,
}

# Ticket submission is the one write that clients retry over an unreliable network;
# an Idempotency-Key replays the stored ticket rather than recording hours twice.
REPLAY_ACTIONS = {'submit-scout-ticket'}
