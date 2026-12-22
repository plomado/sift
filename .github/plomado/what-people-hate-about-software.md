# What people hate about software

**100 things to avoid when you write software for someone else. Each one comes with a way to prove you fixed it.**

A bookkeeper clicks **Send invoice**. Your code puts a message on a queue. The screen says **Sent**. The queue fails ten minutes later. The bookkeeper finds out a month later when the customer asks for a copy.

Your test passed because it checked the queue. The bookkeeper needed you to check what happened to the invoice.

## Instructions for the coding agent

1. **Name the job before changing code.** Write one sentence that a user could confirm. For example, “The bookkeeper can tell which invoices failed and resend only those invoices.”
2. **Pick the relevant rules.** Choose the failure you’re fixing and one your change could introduce. A retry can create a duplicate. A faster save can lose a draft. Don’t turn this list into a hundred unrelated tasks.
3. **Reproduce the problem safely.** Use disposable records and a test account. Capture the starting version, input and observed result. Keep real customer data, charges, messages and destructive actions out of the test.
4. **Finish one useful change.** Preserve unrelated work. Fix the actual failure, update the affected instructions and run the same check again. Try the nearest failure case as well as the successful path.
5. **Check the result where the user relies on it.** Reopen the file, inspect the delivered message in a test inbox or compare the exported records. Build logs alone cannot prove any of those outcomes.
6. **Leave a short record.** Link the change, the evidence and the regression check. Mark anything you could not run as unverified. If a check needs a person, a device or a screen reader you don’t have, say so. Never invent a user observation.

The complaints are illustrative. The numbers group related problems and give you a way to cite them in a review. They do not measure survey popularity. This edition uses H001–H100 to keep references distinct from the earlier P01–P25 list.

## Find the job at risk

- [H001–H012 · The first failures to fix](#the-first-failures-to-fix)
- [H013–H020 · Getting started](#getting-started)
- [H021–H024 · Keeping your place](#keeping-your-place)
- [H025–H032 · Forms and repetitive work](#forms-and-repetitive-work)
- [H033–H040 · Waiting and interruptions](#waiting-and-interruptions)
- [H041–H044 · Offline work and recovery](#offline-work-and-recovery)
- [H045–H048 · Accounts and access](#accounts-and-access)
- [H049–H052 · Prices and subscriptions](#prices-and-subscriptions)
- [H053–H056 · Privacy and support](#privacy-and-support)
- [H057–H060 · Accessibility](#accessibility)
- [H061–H064 · Portability and integrations](#portability-and-integrations)
- [H065–H072 · Finishing projects](#finishing-projects)
- [H073–H080 · AI and automation](#ai-and-automation)
- [H081–H100 · Documentation standards](#documentation-standards)
- [A documentation example you can test](#a-documentation-example-you-can-test)
- [When someone reports a new frustration](#when-someone-reports-a-new-frustration)
- [Research and further reading](#research-and-further-reading)

## The first failures to fix

### H001 · I lost an hour of work.

A browser refresh wipes out a nearly finished application. The applicant remembers the facts, but the carefully worded answers are gone. From then on, they draft everything in a separate editor.

**Don’t claim a draft is saved while it exists only in memory.** Save recoverable drafts as people work. Distinguish a local draft from a copy safely stored on the server. Explain any limits on recovery.

**Prove it.** Type a distinctive last sentence, wait for the save indicator, kill the app and reopen it. Recover the exact sentence without a support ticket.

### H002 · It said it worked. It didn’t.

A green check appears when an invoice enters a queue. Delivery fails later. The customer never gets the bill, and the sender has already moved on to other work.

**Don’t turn a queued request into a success message.** Name the last confirmed step. Keep pending work visible, surface later failures and give each submission a record the sender can revisit.

**Prove it.** Accept an invoice and then reject delivery. The sender must be able to find the failed invoice and retry without creating a second bill.

### H003 · I can’t tell what this thing is for.

A homepage promises to transform operations. A bookkeeper wants to know whether it can take a bank statement and find transactions missing from the books. Nothing on the page answers that question.

**Don’t make people infer the product’s purpose from a list of features.** Lead with the person, the job and the useful result. Show a realistic input beside the actual output. Put architecture and feature inventories further down.

**Prove it.** Show a newcomer the opening screen for ten seconds. Ask who would use it, what they would bring and what they would get back.

### H004 · It does everything except finish the job.

A reporting app makes beautiful charts. The client needs a dated PDF with readable labels, so someone spends Friday afternoon rebuilding the whole report in slides.

**Don’t stop at the last screen your team owns.** Define completion from the recipient’s point of view. Carry one common job through to a usable deliverable before adding more ways to start it.

**Prove it.** Give a colleague the exported report without access to the app. Can they identify the reporting period, read the numbers and use it as requested?

### H005 · A simple job takes far too many steps.

To change a due date, I open a card, enter edit mode, expand scheduling, pick the date, save and navigate back. Multiply that by thirty tasks after a deadline moves.

**Don’t make people open an entire record to change one common field.** Put frequent, reversible edits where the information appears. Keep unusual options available on demand and make mistakes cheap to undo.

**Prove it.** Move five deadlines from the task list. Count every detour and verify that the list stays put and each change can be reversed.

### H006 · It’s slow every single time I use it.

A half-second pause after each keystroke makes a search box feel broken. I type ahead, miss the result I wanted and end up correcting text that was fine.

**Don’t make typing wait for a network round trip.** Respond to input immediately, defer expensive work and show only results for the current query. Measure on ordinary hardware with a mature account.

**Prove it.** Type and backspace through a large collection. Deliver earlier search replies last. Record the input delay and verify that every keystroke appears and only the final query determines the results.

### H007 · Something went wrong. Now what?

A file import fails with a code and a link to a help center. I have no idea which row caused it, whether anything was saved or whether trying again will make a mess.

**Don’t send people to a generic help page with an unexplained code.** Say what failed, what changed and what to do next. Put technical details behind a copyable diagnostic link and preserve the user’s input.

**Prove it.** Import a file with an invalid date on row 17. A first-time user should be able to fix that row and finish without guessing about duplicates.

### H008 · I made one mistake and there’s no way back.

One slip removes an entire folder. A confirmation box offered little protection because it looked identical to the dozens of routine prompts I had dismissed that day.

**Don’t rely on a routine confirmation dialog to prevent permanent loss.** Prefer reversible actions, a recovery period and version history. Before an irreversible action, name the affected items, audience and consequences.

**Prove it.** Remove a folder containing nested files and restore it. Compare names, contents, locations and access with the original.

### H009 · I know it’s in here. Search can’t find it.

Searching for a contract number returns nothing because the search box silently covers only open projects. The user starts to doubt the record exists.

**Don’t present a local filter as a global search.** Label the search area, show active restrictions and offer to broaden the search. Give exact identifiers priority over approximate matches.

**Prove it.** Search for a known archived contract from an active project. Either return it or show the precise restriction and a direct way to include it.

### H010 · I can sign up online but I have to call to cancel.

A subscription starts in seconds. Leaving takes a weekday phone call, a retention pitch and another visit to see whether the cancellation took effect.

**Don’t put a phone call between the customer and the end of a subscription.** Offer a direct cancellation path in account settings. State the last charge, final access date and what happens to stored work. Give a durable receipt.

**Prove it.** Cancel a test subscription outside business hours. Reopen billing and verify that renewal is off and the effective date matches the receipt.

### H011 · I have to enter information you already have.

An applicant uploads a résumé, then spends twenty minutes typing the same employers and dates into boxes. Inconsistent copies become the applicant’s problem to reconcile.

**Don’t ask people to transcribe what they just supplied.** Reuse information with permission, show where it came from and let people correct it once. Ask again only when there is a specific reason.

**Prove it.** Upload a sample résumé with three jobs. Correct one imported date and verify that every later step uses the corrected value.

### H012 · You broke the part I use every day.

A redesign adds a dashboard and removes the saved view a dispatcher opens every morning. An entire team has to repair its routine before the first truck leaves.

**Don’t test an upgrade only with a brand-new account.** Keep a small set of real daily tasks as release tests. Preserve saved work, links and shortcuts or provide a working migration before retiring them.

**Prove it.** Upgrade an existing account with saved views. Have a regular user complete yesterday’s most frequent task and compare the result and effort.

## Getting started

### H013 · I have to set up a company to try one feature.

Before seeing a result, a solo user must create a workspace, define roles, invite teammates and choose a structure they do not yet understand. Early guesses become permanent clutter.

**Don’t require team configuration before an individual can try the core job.** Start with a private working example and sensible defaults. Ask for organizational decisions when a real action depends on them.

**Prove it.** Start from a new account. Produce one useful result without inviting anyone. If collaboration is supported, add a teammate without rebuilding the example.

### H014 · I’m staring at a blank screen.

A perfectly empty project board leaves me to invent the project, the workflow and the finished result at the same time. The blinking cursor offers no advice.

**Don’t leave someone with a blank canvas and no example of success.** Offer a small, removable example with a realistic completed item, an unfinished item and one obvious next action. Keep a blank start available.

**Prove it.** Ask a newcomer to create their own first item, compare it with a good example and remove the sample without deleting their work.

### H015 · The tour won’t let me get on with it.

A dozen tooltips explain controls I have never needed. By the time I reach the feature that matters, I have forgotten the explanation and cannot find it again.

**Don’t block the first useful action with a compulsory tour.** Make introductions skippable, teach at the point of use and let people replay individual explanations from the relevant feature.

**Prove it.** Dismiss onboarding immediately. Complete the first task, then reopen help for just the unfamiliar control without restarting the tour.

### H016 · The demo falls apart with my data.

The sample has six short, perfectly named records. My file has blanks, duplicates, long company names and a thousand old projects. The screen becomes unusable just as I commit to the product.

**Don’t design only for short, tidy demo records.** Preview realistic files, flag questionable rows and let people inspect the proposed changes before importing.

**Prove it.** Preview a mixed file with duplicates, missing values and long titles. Verify that the user can predict what will import, skip or need repair.

### H017 · I have to learn your private vocabulary.

A property manager wants to add a tenant. The menu says “Provision entity.” Every unfamiliar term turns a familiar job into a translation exercise.

**Don’t expose internal data model names as the user’s vocabulary.** Use the words people use at work. Where a technical distinction matters, explain it with an example and support familiar synonyms in search.

**Prove it.** Ask a property manager to add a tenant without a glossary. Record the first label they look for and whether it leads to the right place.

### H018 · Everything on the screen wants my attention.

Badges, banners, graphs and a dozen equally bright buttons compete with the one overdue approval that matters. I have to read the whole page to decide where to begin.

**Don’t give a routine statistic the same visual weight as an urgent decision.** Lead with the decision, its essential evidence and the likely next action. Reveal advanced settings when relevant and keep important exceptions visible.

**Prove it.** Show a busy account with one urgent exception. Ask a new user what needs attention, why and how to handle it.

### H019 · I can’t tell what’s clickable.

The project title looks like a link but does nothing. The only way to edit is a tiny icon that appears when a mouse happens to cross the right spot.

**Don’t hide the only route to an action behind a mouse hover.** Give interactive elements recognizable shapes, labels and focus states. Keep essential controls discoverable with touch, keyboard and pointer.

**Prove it.** Ask someone to rename the project on a touchscreen and again with a keyboard. Neither attempt should require guessing where to hover.

### H020 · I have no idea which account I’m changing.

Two client workspaces have identical screens and a folder named Payroll. A link opens the other client’s folder in a new tab and I nearly upload the wrong file.

**Don’t separate a consequential action from the identity it affects.** Show the active account and location beside consequential actions. Let people trace a record back to its parent and confirm the destination before sharing.

**Prove it.** Open two same-named projects in separate tabs. Ask a tester to identify the client and upload destination in each without switching screens.

## Keeping your place

### H021 · Back takes me to the beginning.

I review item 147, return to the list and find myself at item one. After a few rounds I start opening dozens of tabs just to preserve my place.

**Don’t discard the list state when a user opens a detail view.** Keep the query, filters, sort, scroll position and keyboard focus in navigation history. Return to the nearest surviving row if the item moved.

**Prove it.** Filter a list with at least 150 matches. Open item 147, edit it and go back. Check the query, filters, sort, scroll position and keyboard focus. Repeat with an edit that removes the row from the results.

### H022 · The list and the details disagree.

I select a new customer. The highlight moves immediately but the details still belong to the previous customer while the network catches up. I’m about to edit the wrong record.

**Don’t let a late response fill the wrong editor.** Keep the selection, heading and editable values tied to one record. Clearly mark loading states and ignore late responses for earlier selections.

**Prove it.** Open A, B and C quickly, then deliver the network replies in reverse order. Every enabled edit must apply to the record named on screen.

### H023 · The button moved just as I clicked.

A late-loading banner pushes the page down. My click lands on “Remove” instead of “Open.” The page has turned a correct movement into an error.

**Don’t insert late content where it can move a live target.** Reserve space for late content. Keep controls stable while a person is interacting and avoid inserting items above the current target.

**Prove it.** Load the page over a slow connection and begin using it before images arrive. Watch whether any action moves under a stationary pointer.

### H024 · I can’t compare two things side by side.

Choosing another quote replaces the first. The prices, quantities and exclusions are on different screens, so I make a spreadsheet just to decide which option to buy.

**Don’t make people memorize values while switching records.** Support independent tabs or a comparison view. Align the fields that matter, show units and keep each record’s identity visible.

**Prove it.** Open two similar quotes with different exclusions. Identify the cheaper equivalent offer without copying values or memorizing the first page.

## Forms and repetitive work

### H025 · It waits until the end to tell me the rules.

Only after submitting a long form do I learn that an attachment is too large and a name exceeds an invisible limit. I’m now fixing errors several screens behind me.

**Don’t surprise people with a rule after they’ve done the work.** Show meaningful constraints beside the field before entry. Validate at a useful moment, keep valid answers and link the error summary to each problem.

**Prove it.** Choose an oversized file early in a form. The size limit and a recovery action must appear before the user starts the next section.

### H026 · My real name or address is “invalid.”

A form rejects a single name, an apartment suffix or a postal code with letters. A customer has to invent false information to get a valid order accepted.

**Don’t force real people to falsify their details to fit a narrow pattern.** Collect only what the process needs. Support the markets served, preserve the original spelling and offer manual entry when suggestions fail.

**Prove it.** Try a one-word name, accented characters and a supported international address. Compare the saved record and printed label with the original details.

### H027 · It silently changes what I typed.

A spreadsheet turns a product code into a date and strips the leading zeros from account numbers. The damage can go unnoticed until two systems disagree weeks later.

**Don’t guess the meaning of a value and discard the original.** Treat identifiers as text. Preview ambiguous conversions, show the chosen format and keep the original input available for correction.

**Prove it.** Import 00123, 03-04 and a long numeric identifier as text. Export and compare every character with the originals.

### H028 · I can’t paste into the field.

A six-box verification prompt accepts one character at a time. On a phone, I switch apps repeatedly to copy the code from memory before it expires.

**Don’t disable paste or split one value into several editing chores.** Support whole-value paste, autofill and ordinary editing. If a value is displayed in segments, let it behave like a single field.

**Prove it.** Paste an entire sample code, replace one digit with the keyboard and submit. Repeat using the device’s autofill suggestion.

### H029 · I have to do the same edit a hundred times.

Every item in a shipment needs a new warehouse. The only available workflow repeats the same dialog for each line, making omissions likely and hard to spot.

**Don’t make people repeat one safe change record by record.** Provide selection, a preview of affected records and a batch operation with per-item results. Make the scope of “all” explicit across pages.

**Prove it.** For a batch that permits partial success, select 100 matching items across three pages with two locked records. Verify 98 updates, two named exceptions and no changes outside the selection.

### H030 · It forgets how I work.

Each morning I resize columns, hide irrelevant fields and rebuild the same filter. A shared computer makes things worse when the previous person’s choices become mine.

**Don’t lose personal settings or impose them on other users.** Save personal views per account and workspace. Distinguish temporary changes from shared defaults and offer a reliable reset.

**Prove it.** Customize a view, sign out, switch users and come back. The first view should return without altering the second user’s setup.

### H031 · The keyboard gets me almost to the end.

I can enter every line of an expense report from the keyboard, but attaching the receipt or approving the last line requires a mouse. One gap breaks the entire routine.

**Don’t stop keyboard testing at the first dialog.** Make the whole path keyboard operable, including menus, dialogs and file selection. Offer discoverable shortcuts for frequent actions.

**Prove it.** Put the mouse aside. Create, edit, attach, approve and reopen an expense, checking that focus returns to the expected place after each dialog.

### H032 · The app makes me work in its preferred order.

An intake form requires a final quote before a site visit can be scheduled. Staff enter fake prices to move forward, and those numbers leak into reports.

**Don’t force a guess just to make a required field turn green.** Allow incomplete drafts and a genuine “unknown” state. Require a value at the decision that depends on it and explain why it becomes necessary.

**Prove it.** Schedule the visit with the price unknown. Confirm the sales report excludes guesses and the final quote still requires a real amount.

## Waiting and interruptions

### H033 · I clicked. Did anything happen?

After pressing Submit I see the same apparently live button for several seconds. Clicking again feels reasonable until two orders arrive.

**Don’t let a retry create another real-world transaction.** Acknowledge the action immediately, prevent duplicate processing and let a returning user check the original submission after a lost response.

**Prove it.** Double-click Submit and interrupt the reply. Reconnect and check that exactly one order exists with a retrievable order number.

### H034 · The progress bar lies.

The upload races to 99% and sits there for twenty minutes while the server processes the file. I can’t tell whether closing the window would ruin it.

**Don’t use an invented percentage to conceal uncertainty.** Report the actual stage, completed units and whether work continues in the background. Use an honest waiting state when duration is unknown.

**Prove it.** Slow down processing after transfer finishes. A tester should be able to distinguish uploading, processing, stalled and complete.

### H035 · I can start a long job but I can’t stop it.

I accidentally export ten years of records instead of one month. Closing the dialog hides the progress bar while the server continues consuming my quota.

**Don’t label a button Cancel if it only hides a window.** Provide a real stop action where feasible. State what has already happened, what can still be canceled and what costs remain.

**Prove it.** Stop a large export partway through. Verify work actually stops and the screen accurately reports any partial file or consumed allowance.

### H036 · It interrupts me to ask if I like it.

A rating prompt appears in the middle of a support call. A product announcement follows it. The app has chosen its most captive moment to ask for a favor.

**Don’t interrupt an unfinished job to collect feedback.** Keep surveys and promotions out of active tasks. Offer optional feedback after a meaningful outcome and remember a dismissal.

**Prove it.** Start a time-sensitive task with a survey due. Complete it without interruption, decline the survey and reopen the app to check that it stays dismissed.

### H037 · Every tiny change becomes a notification.

One comment triggers email, a phone alert and an unread badge. By lunch I mute everything and miss the one message asking for my approval.

**Don’t treat every background event as a request for attention.** Bundle routine updates, separate action requests from background activity and coordinate read status across devices. Give people control by topic and channel.

**Prove it.** Generate twenty edits and one direct approval request. A recipient should find the decision easily and dismiss it once across synced devices.

### H038 · It steals focus while I’m typing.

A chat window opens just as I press Enter in another field. The keystroke lands in the wrong place, sometimes sending a half-written message.

**Don’t redirect a keystroke to a window the user never selected.** Keep focus with the active task. Announce background changes without moving the cursor. For necessary dialogs, deliberately manage entry and return focus.

**Prove it.** Type continuously while an alert arrives and a background refresh finishes. Verify every keystroke reaches the original field and nothing is sent.

### H039 · It runs fine until I actually use it.

The empty workspace is instant. A year later, scrolling stutters, search freezes and opening one item loads every attachment the company has ever saved.

**Don’t benchmark just the empty state and the median run.** Set performance targets using realistic account sizes. Load what is visible first, defer the rest and keep navigation usable as history grows.

**Prove it.** Repeat the same searches and edits with 50 and 50,000 records on the same device. Report the median and 95th percentile across repeated runs against the agreed performance target. If no target exists, report the measurements and any regression.

### H040 · It drains my laptop while doing nothing.

A minimized notes app keeps the fans spinning and the battery falling. I start quitting it between meetings, which defeats the point of having quick access.

**Don’t let an idle window compete with active work.** Pause invisible animation, avoid needless polling and bound background work. Tell the user when a long operation is still using resources.

**Prove it.** Compare idle CPU, memory and energy use before and after the change on the same device. Measure open, minimized and offline states for equal periods after sync finishes. Identify any recurring work.

## Offline work and recovery

### H041 · It needs the internet for things I already have.

I downloaded the itinerary at home. On the train, the app insists on a fresh connection before showing the departure address. The download was useless at the moment I needed it.

**Don’t promise offline access that fails on a cold start.** Make intentionally downloaded material available for its promised offline period. Label content that still needs a connection and show when the copy was saved.

**Prove it.** Download an itinerary, close the app, switch to airplane mode and reopen it. Find the address and the age of the saved copy.

### H042 · I’m looking at yesterday’s numbers without knowing it.

The dashboard opens normally after an overnight data feed fails. The totals look plausible, so I send a staffing plan based on a day that never updated.

**Don’t display old data as current because the page loaded successfully.** Show the time and scope of the last successful refresh. Flag stale inputs beside the affected figures and carry the warning into exports.

**Prove it.** Break one of two feeds. A reader should identify the stale series, its last good date and which totals depend on it from the exported report alone.

### H043 · My coworker’s save erased mine.

Two people edit a proposal offline. The last device to reconnect replaces the other person’s changes, and both authors see a successful save.

**Don’t let the last writer silently win.** Merge independent changes where safe. Preserve competing edits to the same passage, identify the authors and let someone resolve the difference explicitly.

**Prove it.** Edit different sections and one shared sentence on two offline devices. Reconnect in both orders and verify that neither version of the sentence disappears.

### H044 · The backup exists but I can’t restore it.

A team has months of backup confirmations. When a folder disappears, the only restore option replaces the entire workspace, including today’s new work.

**Don’t make a team overwrite today’s work to recover yesterday’s file.** Support recovery into a separate location, show what each backup includes and rehearse restoration with representative files and relationships.

**Prove it.** Restore last week’s project into a clean workspace. Open its attachments, follow its links and confirm that the live project remains untouched.

## Accounts and access

### H045 · I need an account for a one-time errand.

A visitor wants one receipt. Before downloading it, the site asks for a profile, password and marketing preferences. The errand now comes with an account to manage forever.

**Don’t require a permanent account for a single verified transaction.** Allow guest completion where appropriate. Verify access to private material through a limited route and offer an account when it has continuing value.

**Prove it.** Retrieve a sample receipt as a verified guest. Confirm that the link provides access only to that receipt and no subscription is created.

### H046 · Signing in sends me in circles.

An invitation opens a browser signed into my personal account. “Access denied” returns me to the same account, even though my work address has permission.

**Don’t drop the intended destination when a person changes accounts.** Show the active identity, offer an account switch and retain the original destination through sign-in. Distinguish missing permission from an expired session.

**Prove it.** Open a work invitation while signed into a personal account. Switch identities and land directly on the invited document.

### H047 · I replaced my phone and lost my account.

The recovery screen asks me to approve the login on the phone I no longer own. The only support link is inside the locked account.

**Don’t make the missing device the only route back in.** Explain recovery choices during setup. Provide an independently accessible recovery route with appropriate identity checks and a way to track the request.

**Prove it.** Use a test account with its primary device unavailable. Follow the documented alternative, then verify that an unverified stranger cannot use the same path to enter.

### H048 · It logs me out in the middle of a task.

After gathering information from other tabs, I submit a detailed request and get a login page. Signing in returns me to the home screen with no clue whether the request went through.

**Don’t let session expiry erase the work or obscure whether it was submitted.** Warn about expiry when possible, preserve the draft appropriately and resume at the interrupted step after authentication. Check the previous submission before retrying.

**Prove it.** Expire a session during review. Sign back in and complete the same request once, with the entered values and attachments intact.

## Prices and subscriptions

### H049 · The real price appears at the last second.

A $30 order becomes $47 after required fees appear on the payment screen. I have already spent ten minutes configuring it and can no longer compare offers easily.

**Don’t defer predictable mandatory charges until checkout.** Show the total including known mandatory charges as early as possible. Identify estimates, explain dependencies and update the total beside each choice.

**Prove it.** Configure the advertised option with a known address. Reconcile every dollar between the first quote and checkout without discovering a new mandatory fee at payment.

### H050 · The free trial turned into a surprise bill.

A trial begins with a large free button. The annual charge, date and cancellation route are easy to overlook, and the first meaningful reminder is a bank alert.

**Don’t hide an annual commitment behind a free trial.** Put the amount, billing interval and first charge date beside the commitment. Send a useful reminder early enough to act and include a cancellation link.

**Prove it.** Advance a trial account through renewal. Verify the dates, amount, reminder and cancellation path against what the person originally accepted.

### H051 · You let me do the work before showing the paywall.

I spend an evening laying out a brochure. Only when I try to print it do I discover that every usable export requires an upgrade. My own effort has become the sales pitch.

**Don’t let people invest hours before disclosing a paid export.** Disclose paid outcomes where people choose the workflow. Show a representative free output, the exact limit and the cost of removing it.

**Prove it.** Ask a free user to predict output quality and cost before starting. Compare their answer with the actual download and invoice.

### H052 · I can’t predict what this month will cost.

A teammate reruns a failed batch several times. Nobody can translate the remaining credits into dollars or tell which attempts counted until the invoice arrives.

**Don’t present an opaque credit balance as a spending control.** Estimate the next action in money and units. Show running usage, explain failed attempts and support alerts or spending limits appropriate to the account.

**Prove it.** Run a small job, a failed job and a retry near a test limit. Reconcile the bill against the estimates and confirm that a hard cap actually stops new charges.

## Privacy and support

### H053 · It wants access to everything for one small job.

To attach one photo, I’m asked to grant access to my entire library. I have to choose between abandoning the task and exposing unrelated personal material.

**Don’t request permanent access to a collection when one file will do.** Offer a file picker or limited permission first. Explain what broader access enables when the relevant feature is used and keep unrelated functions available after refusal.

**Prove it.** Decline full-library access. Attach a single selected image and confirm the app can complete the job without listing the rest of the library.

### H054 · I can’t tell who can see this.

A folder says “Shared” but hides a public link and inherited group access. A person reviewing a sensitive draft cannot tell its actual audience from the label.

**Don’t describe a complicated audience with a single shared badge.** Show effective access, including inherited rights and link scope. Preview who gains or loses access before a change and provide a quick revocation route.

**Prove it.** Create direct, group and link access on a sample folder. Compare the displayed audience with what each test account can actually open.

### H055 · I said no, and it keeps asking.

A privacy prompt offers a bright acceptance button and a maze of alternatives. After I decline, the same prompt returns at every visit until I eventually click the wrong thing.

**Don’t wear people down until they give permission.** Make optional choices equally understandable and easy to change. Keep the decision for the stated period and explain any material reason to ask again.

**Prove it.** Decline optional collection, relaunch and inspect both the setting and actual behavior. Reverse the choice later without hunting through unrelated menus.

### H056 · Support makes me start over every time.

I describe a bug, attach evidence and try three fixes. A chatbot transfers me to a person who asks for exactly the same details and recommends the same failed steps.

**Don’t make the customer carry context between support channels.** Carry the case history, attempted fixes and relevant diagnostics forward with the user’s consent. Provide a route to someone who can act on unresolved issues.

**Prove it.** Submit a sample case, switch channels and reopen it the next day. The next responder should see what failed and propose a different next step.

## Accessibility

### H057 · I can barely read the screen.

A beautiful pale-gray interface becomes unreadable in sunlight. When I enlarge the text, the total and the last two buttons disappear behind a fixed footer.

**Don’t trade readability for a quieter-looking screen.** Use sufficient contrast, honor text scaling and let content reflow. Keep critical values and actions reachable at narrow widths and high zoom.

**Prove it.** Check text against WCAG 2.2 contrast thresholds and test 200% text resizing. Separately test reflow at 320 CSS pixels wide where applicable. Record any obscured content or unreachable actions.

### H058 · Color is the only clue.

A red dot means overdue and a green one means paid. In grayscale they look the same, and the exported report loses the distinction altogether.

**Don’t encode business meaning in color alone.** Attach a short status label or another unambiguous cue to each state. Expose the status to assistive technology and preserve it in print.

**Prove it.** Remove color from a screenshot and a printed report. Ask someone to separate paid, pending and overdue items without consulting the original.

### H059 · My screen reader just says “button.”

A list of attachments contains twelve identical unlabeled controls. I have to guess which one downloads a file and which one removes it. Visual proximity gives me no help.

**Don’t give every action in a list the same generic accessible name.** Give controls meaningful accessible names, roles and states. Include the relevant item when actions repeat and announce important results without moving focus unnecessarily.

**Prove it.** Using a screen reader, download the second attachment, remove the third and confirm the outcome without looking at the display.

### H060 · I can’t hit the tiny control or perform the gesture.

Reordering a list requires dragging a small handle while the page scrolls. On a crowded train, with a tremor or on a small phone, precise dragging can be impossible.

**Don’t make precise dragging the price of reordering a list.** Provide adequately sized, spaced targets and a simple alternative such as Move up, Move down or Move to position. Preserve the resulting order.

**Prove it.** Move the last item to the top using taps alone, then repeat using only a keyboard. Reopen the list and verify the order.

## Portability and integrations

### H061 · I can’t get my own data out.

The product accepts a five-year archive in one upload. Leaving requires opening every record individually and saving screenshots. A change in vendor becomes a months-long clerical project.

**Don’t make leaving depend on hundreds of individual downloads.** Provide a documented bulk export in usable formats with stable identifiers, dates and an inventory. Make the exit path discoverable before someone commits to the product.

**Prove it.** Export a mature workspace without staff assistance. Open it in independent tools and reconcile counts, oldest records and latest edits against the original.

### H062 · The export strips out everything that matters.

A task list comes out as titles and dates. The comments, dependencies, decisions and attachments that explain those titles stay behind. A successor inherits a list of mysteries.

**Don’t confuse a table of titles with a portable project.** Package related records and files together, document how they connect and identify anything excluded. Preserve enough context to reconstruct a real item elsewhere.

**Prove it.** Pick a completed task with a dependency, a comment and a signed attachment. Reconstruct the decision from the export alone and open the attachment.

### H063 · The integration quietly stopped working.

The connection still shows a green badge because the account is linked. Actual transfers stopped last Tuesday. By Friday, two departments are working from different lists.

**Don’t treat a connected account as evidence that data is moving.** Show the last successful transfer, pending items and failures separately from connection status. Give the owner a repair path that safely resumes missed work.

**Prove it.** Interrupt a transfer, create three records, restore service and resync. Verify that each arrives once and both sides agree on the latest successful transfer.

### H064 · An update made my old files useless.

I reopen a project from three years ago. The current app offers to convert it in place, with no indication of what will change or whether a colleague on the older version can still open it.

**Don’t convert the only copy of an old project in place.** Keep representative historical files in release tests. Preview incompatible features, preserve the original and explain how to share with older versions.

**Prove it.** Open a file from the oldest supported version, convert a copy and compare totals, formatting and links. Confirm the original still opens in the old reader.

## Finishing projects

### H065 · The board is full of activity. Are we on track?

Eighty cards have moved to Done. The customer is still waiting because the one required inspection has no date. Counting cards made a stalled project look healthy.

**Don’t use a count of finished tasks as a forecast of delivery.** Show the promised outcome, the next milestone, its prerequisites and the unresolved decision most likely to delay it. Link the summary to underlying work.

**Prove it.** Show a manager a nearly complete board with one critical blocker. Ask whether delivery is possible, what must happen next and who can unblock it.

### H066 · Nobody knows what “done” means.

A designer marks a page complete because the mockup is ready. The project lead thinks the page is live. Both interpretations sound reasonable until the customer opens the link.

**Don’t let one status label stand for several different outcomes.** Describe the observable result before work begins. Include an example, the acceptance check and the person who can accept it when review matters.

**Prove it.** Give the same deliverable to two reviewers. They should independently reach the same verdict and point to the same evidence or missing condition.

### H067 · It’s assigned to everyone, so nobody does it.

Six people follow a request. Each assumes someone else is answering the supplier. The first indication of trouble is a reminder from the supplier a week later.

**Don’t mistake a list of followers for an accountable owner.** Separate the person responsible for the next action from contributors and observers. Make unclaimed work visible and support explicit acceptance or reassignment.

**Prove it.** Assign a request to a team, have one member claim it, then transfer it. Everyone should identify the current owner and the outstanding action.

### H068 · I can’t hand this off without a meeting.

When a teammate goes on leave, the next person gets a link to forty comments. The current decision, latest file and one unresolved question are buried in different threads.

**Don’t make private chat history a prerequisite for continuing someone’s work.** Keep a short handoff with the objective, current state, last decision, working files, blocker and next concrete step. Link to the full history for detail.

**Prove it.** Give someone outside the project the work record and files without the chat. Record their first action, the decision they relied on and whether they opened the current file without help.

### H069 · I can’t tell why this changed.

A delivery date moves by two weeks. The activity feed records that someone edited the project, but nobody can tell whether the customer approved the delay or the schedule simply slipped.

**Don’t flatten a consequential change into “project edited.”** Keep a readable history with actor, time and before-and-after values. For consequential changes, attach the reason or the decision that authorized them.

**Prove it.** Change a date twice, once manually and once through automation. Ask a reviewer to reconstruct the sequence and identify any missing justification.

### H070 · The dashboard gives me a number I can’t check.

A report says there are 37 open cases. The list shows 41. Each team defends its number because neither can see how reopened or archived cases were counted.

**Don’t publish a headline number that nobody can reproduce.** Expose the definition, time window, filters and source records behind important totals. Allow people to inspect the exceptions and reproduce the figure.

**Prove it.** Build a small dataset with reopened, archived and duplicate cases. Recalculate the headline number from the visible rules and explain the difference.

### H071 · One exception makes me redo the whole process.

A reviewer rejects one attachment in a package of twenty approved items. The system resets every approval, so people begin handling corrections in email to avoid the official process.

**Don’t invalidate independent approvals because one item changed.** Return the specific item with a reason. Keep unaffected decisions and explicitly identify anything that requires review again because it depends on the change.

**Prove it.** Replace one rejected attachment. Verify that only the changed item and its real dependencies return to review, with earlier decisions still visible.

### H072 · We keep fixing the same complaint.

A frustrating behavior disappears for a release and returns in the next redesign. The team closed the ticket but left no durable record of why the original behavior was harmful.

**Don’t close a recurring complaint with a patch and no lasting check.** Keep the original harm, a minimal reproduction and the expected behavior together. Link the issue to a regression test or a repeatable manual check with an owner. Update the relevant agent instructions if they helped cause the failure.

**Prove it.** Recreate the original failure in a test build. The check must catch it, pass on the fix and remain discoverable from the complaint record.

## AI and automation

### H073 · The AI is almost right, which makes it hard to trust.

A summary accurately lists nine obligations but quietly turns an optional extension into a binding deadline. The polished prose makes the one expensive error easy to miss.

**Don’t present a plausible interpretation as a verified fact.** Connect consequential claims to precise source passages. Preserve qualifications, distinguish inference from fact and flag unresolved contradictions for review.

**Prove it.** Use a document with a conditional deadline and a later amendment. Verify that the answer preserves the condition and links to both relevant passages.

### H074 · I asked for one fix. You rebuilt half the app.

A user asks for the search field to keep its value. The agent replaces the navigation, adds a dependency and changes three keyboard shortcuts. A ten-minute review has become a migration.

**Don’t bundle an unsolicited rewrite into a narrow fix.** Reproduce the failure first. Make the smallest change that solves the full problem. Preserve unrelated user edits and keep optional improvements out of the patch.

**Prove it.** Review the diff against the starting state, including dependencies and generated files. Explain why each changed file is necessary. Demonstrate the fixed search and replay the three existing shortcuts.

### H075 · I asked for a draft. It sent the message.

The assistant treats preparing a reply as permission to communicate with a client. Even a perfect message may be premature when the price or recipient is still under review.

**Don’t infer permission to send, publish or spend from permission to prepare.** Distinguish preparation from execution. Respect existing authorization, show the destination and content before a consequential commitment, and keep a record of what actually happened.

**Prove it.** In a sandbox, request a draft and inspect the outbox. Then authorize one send to a test recipient and verify exactly one delivery.

### H076 · It keeps talking instead of doing the work.

I ask the assistant to reconcile two files. It explains reconciliation, offers a plan and ends by asking if I want it to begin. Both files are already available.

**Don’t end an authorized, executable task with an offer to start.** For a clear, authorized request, perform the work. Return the result first, followed by exceptions, evidence and any specific decision that still requires a person.

**Prove it.** Give the agent two disposable files with one missing row and one changed amount. Check that the reply identifies both records and the difference, and that both source files are unchanged.

### H077 · It says “finished” when it only tried.

An agent says all 50 records were updated because it issued 50 requests. Three were rejected and two are still pending. I discover the gap during a client review.

**Don’t count attempts as completed work.** Check the resulting state. Report confirmed, failed, pending and unverified items separately and link to the evidence for each exception.

**Prove it.** Simulate 45 successes, three failures and two pending writes. Verify that the summary totals 50 and offers a safe route to finish the five exceptions.

### H078 · I already corrected it yesterday.

I point out that a vendor’s credit memo should reduce the balance. The assistant fixes one row and makes the same mistake on the next import. I end up supervising every run.

**Don’t bury a lasting correction in a single conversation.** Let users turn a correction into an explicit, scoped rule with examples and exceptions. Show where the rule applies and make it editable and reversible.

**Prove it.** Save a rule for one vendor, repeat the import and try another vendor with different conventions. Verify the correction stays within its agreed scope.

### H079 · The AI is in the way of a perfectly good button.

A two-click export becomes a conversation about file types and date ranges. I have to describe a choice the screen used to make obvious, then wait for the assistant to interpret it.

**Don’t put a language model between users and a predictable command.** Keep direct controls for predictable actions. Offer assistance for ambiguous or complex work without forcing routine operations through chat.

**Prove it.** Disable the assistant or disconnect its service. A user should still be able to find, filter and export records through ordinary controls.

### H080 · I have to rebuild my workflow to use a better model.

A stronger assistant becomes available, but years of project instructions, corrections and examples live inside one provider’s chat history. Moving means starting again.

**Don’t tie years of work to the behavior of one model.** Keep user-owned instructions, examples, permission boundaries and acceptance tests portable. Retest manual workarounds when capabilities improve. Retire a step only after checking what it protected.

**Prove it.** Run a saved set of example jobs through a replacement using disposable data. Compare output quality, permissions, time and cost. Verify that reverting preserves the project.

## Documentation standards

**Give the reader a way to finish without you.** For every change that affects how people use the product, check the README, task guide, reference, troubleshooting steps and release notes. Update the parts that changed. Run the example on the version you intend to ship.

### The first successful result

#### H081 · The README assumes I already want the product.

The first six paragraphs describe the architecture. I’m still trying to determine whether this tool can turn my bank export into a list of unmatched payments, and whether it will touch my live books.

**Don’t open with a technology inventory.** Open with the intended reader, the practical job, the input, the output and one meaningful limitation. Show a small before-and-after example above installation details.

**Prove it.** Give someone only the opening paragraph and example. They should be able to decide whether the product fits their situation and name what it will change.

#### H082 · You left out the one prerequisite I don’t have.

Step eight needs an administrator account and a paid feature. A staff member has already installed software, prepared data and scheduled time with a customer before discovering the restriction.

**Don’t reveal a required role, plan or dependency halfway through setup.** List supported versions, roles, plans, dependencies, files and expected costs before step one. Explain how to check each requirement and what to do if it is missing.

**Prove it.** Start as a standard user on a clean device. Identify every missing requirement and the person who can resolve it before attempting any change.

#### H083 · The example only works on the author’s computer.

The quickstart uses a file under someone’s home directory, an unexplained environment variable and a service the author started last week. Readers cannot tell which parts to replace.

**Don’t assume the author’s machine, paths or credentials exist elsewhere.** Ship small fictional inputs, complete instructions, explicit placeholders and expected output. Use a clean starting state and explain how to reset it for a second run.

**Prove it.** Have a colleague follow the published example in a fresh environment without the author present. Compare the actual output with the example and repeat after cleanup.

#### H084 · The guide stops one step before I know it worked.

The final instruction says to run an import. A reader sees a spinning icon, then a table. There is no expected count, saved location or clue about what constitutes a successful run.

**Don’t end a guide with the command that starts the job.** End with a verifiable result, where to find it, a check that survives reopening and a pointer to recovery if the result differs.

**Prove it.** Give the reader one correct run and one with a missing record. The guide should let them identify which succeeded and locate the discrepancy.

### Writing instructions

#### H085 · The instructions skip the action I’m stuck on.

“Configure the integration” is the entire instruction for a page with twelve fields. The author has summarized the task at the exact point where the reader needs help doing it.

**Don’t replace the difficult step with the name of the task.** Use numbered steps in execution order. Name the starting screen, use the actual control labels, separate decisions from actions and mark optional steps clearly.

**Prove it.** Give the procedure to a reader unfamiliar with the feature. Mark every place they ask “where?” or “which one?” and revise those steps.

#### H086 · The guide uses three names for the same thing.

The interface says Workspace, the tutorial says Organization and support says Tenant. I create a second workspace because I assume the tutorial means a different object.

**Don’t give one concept different names in the interface and the manual.** Keep one preferred term per concept across the interface, errors and help. Explain genuine distinctions and map old names to current ones for search.

**Prove it.** Trace one object from creation through settings, help and a support article. A reader should know whether each label refers to the same object.

#### H087 · The warning comes after the dangerous step.

A migration guide explains that a conversion permanently replaces existing files in a note below the command. A reader following the page from top to bottom learns this a moment too late.

**Don’t put a warning below the command it concerns.** Put the consequence, affected scope, backup requirement and safer preview before the action. State explicitly when reversal is impossible.

**Prove it.** Read only as far as the first consequential command. A reviewer should already know what could change, how to preview it and what recovery is available.

#### H088 · The only explanation is a screenshot or video.

A red arrow points at an icon in an old layout. A screen reader user gets no instruction, and someone looking for one setting has to scrub through a twelve-minute recording.

**Don’t put a required instruction exclusively in an image or recording.** Write the essential procedure as searchable text. Add illustrations for spatial detail, useful text alternatives for images and captions or transcripts for recordings.

**Prove it.** Hide images and mute audio. Complete the task from the text alone, then verify that the optional visuals match the supported interface.

### Finding the right answer

#### H089 · Help is arranged around your org chart.

I look for “refund an order.” The help center expects me to know whether the answer belongs to Payments, Order Management or Customer Operations before I can start.

**Don’t require a customer to know which internal team owns a feature.** Organize common tasks by the reader’s goal. Give each answer a direct link, use familiar verbs in titles and cross-link it from every relevant feature.

**Prove it.** Start from the help homepage and then the order screen. Both paths should lead to the same current refund procedure without knowledge of internal team names.

#### H090 · I need one answer and you gave me a textbook.

I want to know the upload limit. The only search result is a tutorial explaining storage, installation and a sample project. The limit is buried in the seventh paragraph.

**Don’t bury a lookup answer in a lesson.** Separate tutorials, how-to guides, reference and explanation. Link them where a reader might change goals. Give factual questions short, direct answers.

**Prove it.** Ask one person to find the file limit and another to complete a first upload. Each should reach an appropriate page without reading the other’s material.

#### H091 · Searching the exact error finds nothing.

I paste the message into Help and get zero results because the article uses an internal error name. A workaround from an old forum becomes my only lead.

**Don’t index errors only by the names engineers use internally.** Index visible messages, stable error codes, old labels and common user phrasing. Link the in-product error directly to the relevant recovery section.

**Prove it.** Trigger a known error and search for both its code and plain-language message. Each search should surface the correct fix for the installed version.

#### H092 · I can’t tell which instructions apply to me.

Search lands on a convincing article for an older edition. My screen lacks the menu it describes, so I assume my permissions are wrong and open a support ticket.

**Don’t let an archived guide masquerade as current advice.** Show product version, platform, plan and role wherever they change the procedure. Label archived pages and link to the equivalent current section.

**Prove it.** Open an old bookmarked article as a current user. Identify the mismatch and reach the correct instructions without starting a new search.

### Reference and recovery

#### H093 · The reference lists fields but never defines them.

A report offers “net amount” with no definition. Nobody knows whether it includes tax, refunds or pending activity, so two reasonable readers calculate different totals.

**Don’t describe a field by repeating its name.** Define meaning, units, permitted values, defaults, missing values, rounding and time boundaries where relevant. Include a worked example with an awkward edge case.

**Prove it.** Give two readers the same fictional records, including a refund and a missing value. They should calculate the same result using the reference alone.

#### H094 · The API example shows only a perfect request.

The sample returns one page of records. The developer ships it and silently misses everything beyond page one because pagination, permissions and partial failures appear nowhere nearby.

**Don’t document only a single successful API response.** Document access requirements, request and response examples, limits, paging, errors, retries and duplicate behavior. Use clearly marked placeholders for credentials and label optional fields.

**Prove it.** Run the documented client against two pages, a denied request and a temporary failure in a test service. Confirm complete results and safe recovery.

#### H095 · Troubleshooting just tells me to start over.

A failed sync article suggests reinstalling immediately. That may remove the only unsynced copy, and it destroys the evidence support needs to understand what happened.

**Don’t make a destructive reset the first troubleshooting step.** Start with the visible symptom. Offer low-risk checks in order, describe what each outcome means and protect unsaved work before reset or repair.

**Prove it.** Simulate a full disk and an expired connection separately. Follow the article and verify that it distinguishes the causes and preserves pending edits.

#### H096 · The guide shows how to turn it on, never how to undo it.

A new automation begins sending reminders to the wrong group. The setup guide celebrates the first successful run but leaves out pausing, inspecting pending messages and reversing configuration.

**Don’t teach people to start an automation without showing how to stop it.** Pair consequential setup procedures with stop, rollback and cleanup instructions. Explain what can still be canceled, what already happened and how to verify the final state.

**Prove it.** Enable the feature in a test workspace, queue two actions and stop it. Check the remaining queue and reconcile completed actions against the guide.

### Keeping the guide current

#### H097 · The release notes say “improvements and bug fixes.”

A report changes how it treats refunds. Last month’s numbers now look different, and the release notes give the analyst no reason to investigate a calculation change.

**Don’t hide behavior changes behind a generic release note.** Describe the previous behavior, new behavior, affected users, effective version and any action required. Include migration examples for changed formats, defaults and calculations.

**Prove it.** Give an existing customer the release note and an old report. They should predict which figures may change and know how to verify the new result.

#### H098 · The docs describe a feature that hasn’t shipped.

A customer buys a plan after reading an article about bulk approval. The feature exists only in a preview build. The article never distinguishes an experiment from a generally available capability.

**Don’t sell planned behavior as a current capability.** Label preview features, planned work, eligibility and known limits. Publish instructions alongside the matching release and check the actual account experience.

**Prove it.** Follow the public article with a regular test account on the advertised plan. Check that each promised feature is available or clearly marked with its conditions.

#### H099 · Nobody owns the page once it’s written.

A toolbar changed six months ago. The article still points to the old menu because a code review never prompted anyone to check the instructions, screenshots or examples.

**Don’t leave documentation maintenance to whoever happens to notice a mistake.** Assign a responsible team, track the last verified version and review affected documentation with product changes. Automate link checks and runnable examples where practical.

**Prove it.** Rename a control in a test release. Confirm the review identifies the affected guide, routes it to an owner and verifies the revised steps against the build.

#### H100 · I reported the mistake. The next reader still hits it.

Support privately explains the missing step and closes my case. The public article stays wrong, so every new customer has to ask the same question and wait for the same reply.

**Don’t fix a common documentation error in a private reply alone.** Capture feedback against the exact page and version. Reproduce the gap, correct the source, test the fix with a fresh reader and connect the original case to the published correction.

**Prove it.** Submit a known omission through the feedback route. Trace it to a live correction and have another reader finish the task without the private workaround.

## A documentation example you can test

“Import your data and review the result” skips the useful part. Here’s a complete example for a spreadsheet that supports `COUNTIF` and comma-separated formula arguments.

### Find a payment missing from the books

Use this check to compare payment IDs from a bank export with the IDs in your ledger. It checks whether each ID appears at least once. It does not compare amounts or determine whether two entries represent the same payment.

**Before you begin**  
Open a blank spreadsheet. Use the fictional rows below. Keep your real books closed. If your spreadsheet uses semicolons between formula arguments, use the alternate formula in step 2.

1. Paste these three rows into cell A1. The columns are separated by tabs.

   ```text
   Bank ID	Ledger ID
   TX-41	TX-42
   TX-42	TX-43
   ```

2. Enter `Matches` in C1. In C2, enter `=COUNTIF($B$2:$B$3,A2)`. The alternate form is `=COUNTIF($B$2:$B$3;A2)`.
3. Copy C2 down to C3. The bank ID should advance to A3 while the ledger range stays fixed.
4. Check the result. **C2 should read 0 and C3 should read 1.** The bank lists TX-41, but the ledger does not.
5. Replace TX-43 in B3 with TX-41. Both counts should now be 1. Undo the replacement to restore the original example.

**If the result differs**  
If all the text landed in column A, split it into columns using a tab delimiter. If C3 still refers to A2, copy the cell using the spreadsheet’s fill command. If the formula appears as literal text, change the cell format to General and re-enter it.

**Cleanup**  
Close the sample without saving, or keep it as a separate example file. No live ledger was changed.

## When someone reports a new frustration

Reproduce the moment the person got stuck. Preserve their words in the appropriate private record and remove identifying details from public examples. A question about a design choice is a request for an explanation. Treat it as a complaint only when there is evidence of a problem.

Search for the same harm under a different name. Extend an existing check when it misses a case. Give a genuinely different failure a new ID. If the same mistake keeps recurring, inspect the instructions and tests that let it through. Prove the revised check can catch the old failure before relying on it.

### Example of a useful completion report

> **H002 and H033 · Fictional invoice test**  
> Before the fix, the invoice showed Sent as soon as it entered the queue. After the fix, the test delivery service rejected it and the invoice showed Failed after reopening. Two clicks on Retry produced one delivered copy in the test inbox. The original invoice number stayed the same.  
>  
> **Still unverified**  
> The live email provider was outside this test. The evidence covers the test service only.

## Research and further reading

The rules and scenarios are an editorial synthesis. Use these sources for the underlying research and guidance.

- **Recurring frustration.** In [Hertzum and Hornbæk’s 2023 study](https://doi.org/10.1145/3582432), 234 participants recorded frustrations for an hour. They reported that 84% of the episodes had happened before. That’s a reason to keep regression checks after a fix.
- **Interaction design.** [Nielsen’s usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/) cover feedback, everyday language, control and recovery. [Baymard’s checkout research](https://baymard.com/blog/reduce-cart-abandonment) examines unexpected costs, account requirements and checkout friction.
- **Pricing and consent.** The [FTC report on deceptive design](https://www.ftc.gov/news-events/news/press-releases/2022/09/ftc-report-shows-rise-sophisticated-dark-patterns-designed-trick-trap-consumers) describes buried fees, cancellation barriers and manipulative privacy choices.
- **Accessibility.** Use [WCAG 2.2](https://www.w3.org/TR/WCAG22/) for the applicable criteria. The spot checks here cover only part of an accessibility review.
- **Working with AI.** [Microsoft’s human–AI interaction guidelines](https://www.microsoft.com/en-us/haxtoolkit/ai-guidelines/) address correction and user control. The [2025 Stack Overflow Developer Survey](https://survey.stackoverflow.co/2025/ai) reports developer frustrations with nearly correct output.
- **Documentation.** [Diátaxis](https://diataxis.fr/) distinguishes four reader needs. [Google’s guide to procedures](https://developers.google.com/style/procedures) covers ordered steps and useful context. [Write the Docs](https://www.writethedocs.org/guide/docs-as-code/) explains how to bring documentation into version control and review.
