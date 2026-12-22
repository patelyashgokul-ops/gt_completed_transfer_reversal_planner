# Completed Transfer Reversal Planner

Golok Technology · Odoo 20 Community · Inventory · OPL-1

## Start an investigation

1. Copy the add-on directory into a configured addons path, restart Odoo, update the Apps list and search for Completed Transfer Reversal Planner with the Apps filter removed. Install it with Inventory.
2. Select the relevant company. Inventory Managers can create, refresh and archive plans. Inventory Users can read permitted plans. Company access applies to every row. Additional stock visibility restrictions can disable planning and history for safety.
3. Open a completed receipt, internal transfer or delivery. Select **Plan Reversal**, enter the correction reason and save. Saving immediately analyzes the draft. No approval is required.
4. Open **Reversal Plans** on the transfer to revisit investigations, or use the Inventory operations menu. The date and revision identify the current saved snapshot. Refresh replaces the analysis. Archive preserves a read-only snapshot. Uninstall removes planning history.

## Read the plan

Quantities are per original detail in the product unit. Compare lots and serials separately. Remaining equals completed less net completed returns. Eligible subtracts pending direct returns too. Candidate, blocked and review divide eligibility when the chain reconciles. For incomplete evidence treat all affected figures as provisional and investigate the explanation. Free and reserved are location snapshots that can repeat across rows. Never total them.

**Example.** Ten units move from A to B. Two go on to a customer. With eight free at B and no other commitments, eight are candidates for B to A. Confirm custody and a legitimate customer return for the other two. Only then reconsider their onward return to A.

Movement dependencies separate explicit links from possible independent activity. Use Transfers to inspect source documents. Stock at a location does not establish origin. Untracked stock and shared lots may be commingled.

Read steps in order. A candidate needs a final physical check. A blocked quantity cannot currently be recommended, including stock still downstream. A conditional step depends on a preceding physical operation. Manual review requires investigation. The same units may appear on successive legs. Do not add step quantities together.

## Before acting

Refresh after deliveries, returns or reservation changes. Plans may overlap and never reserve inventory or guarantee future availability. Verify the actual location, quantity, unit, owner and tracking details. For an authorized return open the relevant completed transfer separately, choose the standard Return action, check quantities and tracking and validate only after the corresponding physical operation. Review billing and valuation separately. The planner never creates stock or accounting transactions.

Investigate exchanges, ambiguous merged or split origins, incomplete links, packages, third-party ownership, scrap, manufacturing and cross-company movements manually. For a busy plan reload and retry. For missing records check active companies and stock access with your administrator. For archived results start a new plan. If quantities cannot be reconciled at product precision, check the source units before retrying.

Support and demos — patelyash.gokul@gmail.com. Include the plan revision, operation type and a redacted description of the issue.
