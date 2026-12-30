"""Each guard in the kit and its Worker is broken on purpose, and the tests have to go red.

`python mutants.py` runs them all; `python mutants.py job.mjs lib.mjs` only the guards of those files.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).parent
FILES = ("openhouse.py", "test_openhouse.py", "fubkit.py", "test_fubkit.py", "test_fubworker.py", "test_job.py", "test_jobclients.py", "worker.mjs", "lib.mjs",
         "job.mjs", "plan.json", "wrangler.toml", "BUILD_SHEET.md", "qr")
# The tests that can see a file's guards, the quicker ones first.
TESTS = {"openhouse.py": ("test_openhouse",), "fubkit.py": ("test_fubkit", "test_fubworker"), "job.mjs": ("test_jobclients", "test_job"),
         "lib.mjs": ("test_fubworker", "test_fubkit", "test_job", "test_jobclients"), "worker.mjs": ("test_fubworker", "test_fubkit", "test_job", "test_jobclients")}
MUTANTS = {
    "openhouse.py": {
        "consent is not checked": ('if visit.get("consent") != "yes":', "if False:"),
        "a second sign-in restarts the plan": ('if on_plan(client, person_id, listing["action_plan_id"]):',
                                               "if False:"),
        "only the first page of plans is read": ('if not rows or offset >= body["_metadata"]["total"]:', "if True:"),
        "an archived source still looks for a person": ("if status == 204:", "if False:"),
        "a bad email goes through": ('if "@" not in email or not first:', "if False:"),
    },
    "fubkit.py": {
        "a sender may lack an address": ('if not sender.get(field, "").strip():', "if False:"),
        "a sender may lack a brokerage": ('("business", "brokerage", "mailing_address", "email", "phone")',
                                          '("business", "mailing_address", "email", "phone")'),
        "wording need not name the sender": ('if "{%s}" % name not in words:', "if False:"),
        "sample names pass once demo is off": ("problems += samples(plan)", "pass"),
        "the demo setting is not read": ("live=not demo_on(", "live=False and demo_on("),
        "the sample site passes": ('if SAMPLE_SITE in plan["site_url"]:', "if False:"),
        "an example video link passes": (r'if re.search(r"(^|\.)example(\.(com|net|org))?$", host):', "if False:"),
        "a listing may lack a video": ('if wants_video and not listing.get("video", "").startswith("https://"):',
                                       "if False:"),
        "an open window is not checked": ("if not (start.tzinfo and end.tzinfo and start < end):", "if False:"),
        "a daily cap of nothing passes": ('if not (isinstance(plan.get("daily_cap"), int) and plan["daily_cap"] > 0):',
                                          "if False:"),
        "implied consent never ends": ("if window and days and max(days) > window:", "if False:"),
        "voicemail needs no box": ('if do == "voicemail" and seq["consent"] != "express_voicemail":', "if False:"),
        "an unknown merge field passes": ("if field not in MERGE_FIELDS:", "if False:"),
        "a text carries no stop word": ("Reply STOP to unsubscribe, or: %s", "Opt out: %s"),
        "a long text passes": ("if len(longest) > TEXT_LIMIT:", "if False:"),
        "a dry run creates templates": ("if row is None:\n                if write:", "if row is None:\n                if True:"),
        "an unchanged template is written again": ("if not changed:", "if False:"),
        "edited wording is written over": ("if write and overwrite:", "if write:"),
        "only the first page of templates is read": ('if not page or len(rows) >= body["_metadata"]["total"]:',
                                                     "if True:"),
        "a wait is not obeyed": ("if error.code != 429 or attempt == 5:", "if True:"),
        "the text merge uses the email's field name": ('"templateId": template_id, "personId": person_id,',
                                                       '"templateId": template_id, "mergePersonId": person_id,'),
        "a restored lead stays paused": ("        resume(api, row[\"id\"])\n", "        pass\n"),
        "retire takes untagged people": ('if TEST_TAG in row.get("tags", []) and row.get("stage") != "Trash":',
                                         'if row.get("stage") != "Trash":'),
        "a consent file writes over a no": ('if OPTED_OUT_TAG in person.get("tags", []) or current == "withdrawn":',
                                            "if False:"),
        "a consent file writes over a yes": ('if current.startswith("express"):', "if False:"),
        "a shorter basis replaces a longer one": ("if ends >= date + datetime.timedelta(days[basis]):", "if False:"),
        "a consent dry run writes": ("if not kept and write:", "if not kept:"),
        "a future consent date is taken": ("or date is None or date > today:", "or date is None:"),
        "preflight passes without an inbox": ('(bool(me.get("connectedEmail")),', "(True,"),
    },
    "worker.mjs": {
        "a real person gets into the demo": ('if (env.DEMO === "1" && (!demoEmail(email) || (phone && !demoPhone(phone)))) {',
                                             "if (false) {"),
        "anyone real can be unsubscribed from the demo": (
            'if (env.DEMO === "1" && !(byEmail ? demoEmail(value) : demoPhone(value))) {', "if (false) {"),
        "a robot is saved": ('if (signin && form.get("leave_blank")) {', "if (false) {"),
        "a web address passes as a name": ("if (WEB_ADDRESS.test(first) || WEB_ADDRESS.test(last))", "if (false)"),
        "no limit on tries": ("if (!success) return", "if (false) return"),
        "a huge form is read": ("if (!text || text.length > MAX_BODY)", "if (!text)"),
        "what was typed is lost": ('value="${escape(typed.get(name) || "")}"', 'value=""'),
        "what was typed is not escaped": ('value="${escape(typed.get(name) || "")}"', 'value="${typed.get(name) || ""}"'),
        "a code works outside its open house": ("if (signin && closed(listing, now)) {", "if (false) {"),
        "the day has no cap": ("if (signin && await overCap(env, now)) return", "if (false) return"),
        "a failed submission is dropped": ('await enqueue(env, signin ? "signin" : "unsubscribe", data, now);',
                                           'throw new Error("dropped");'),
        "what was already sent is forgotten": ("{ visit: read, listing: listing.id, ...progress }",
                                               "{ visit: read, listing: listing.id }"),
    },
    "lib.mjs": {
        "no tick still starts a follow up": ("const start = asked && !optedOut && !visit.agent;",
                                             "const start = !optedOut && !visit.agent;"),
        "an unsubscribe is forgotten": ("const start = asked && !optedOut && !visit.agent;",
                                        "const start = asked && !visit.agent;"),
        "someone with an agent is followed up": ("const start = asked && !optedOut && !visit.agent;",
                                                 "const start = asked && !optedOut;"),
        "an agent's client keeps their running plans": (
            "for (const each of await api.people({ email })) await pausePlans(api, each.id);", ""),
        "the agent mark is never cleared": ("for (const each of known.filter((p) => p.tags?.includes(HAS_AGENT))) {",
                                            "for (const each of []) {"),
        "a voicemail tick gets the texting source": ("visit.follow ? SOURCE : VOICEMAIL_SOURCE", "SOURCE"),
        "voicemail needs no tick": ('if (!(seq.consent === "express_voicemail" ? visit.voicemail : visit.follow)) continue;',
                                    "if (!(visit.follow || visit.voicemail)) continue;"),
        "a second sign-in restarts the plan": ("if (!rows.some((row) => row.actionPlanId === planId)) {", "if (true) {"),
        "only the first record on an email is looked at": ("known.some((person)", "known.slice(0, 1).some((person)"),
        "a waiting sign-in ignores a later unsubscribe": ("if (row && row.at > at.toISOString()) return row.at;",
                                                          "if (false) return row.at;"),
        "a late unsubscribe is not written on the person": ("if (since) await unsubscribe(", "if (false) await unsubscribe("),
        "a retry writes the visit twice": ("if (!progress.sent) {", "if (true) {"),
        "an archived source goes on": ("if (sent.status === 204)", "if (false)"),
        "a busy answer is not retried": ("if (response.status === 429 && attempt < 2) {", "if (false) {"),
        "a missing plan is said to nobody": ("if (missing) await", "if (false) await"),
        "a ready made plan is used in a real account": ('env.STAND_IN === "1" ? plans.get', "true ? plans.get"),
        "unsubscribing leaves plans running": ('rows.filter((r) => r.status === "Running" && !keep(r))', "[]"),
        "consent on file is overwritten": ("} else if (!known.length) {", "} else {"),
        "a store that is down stops a sign-in": ("console.error(`unsubscribes not read: ${error.message}`);",
                                                 "throw error;"),
        "a store that is down stops an unsubscribe": ("console.error(`unsubscribe not remembered: ${error.message}`);",
                                                      "throw error;"),
    },
    "job.mjs": {
        "a run goes over the free limit": ("const LIMIT = 45;", "const LIMIT = 4500;"),
        "demo mode changes the account": ('if (env.DEMO !== "1") steps.push(', "steps.push("),
        "an unsubscribed person runs on": ('basisOf(person) === "withdrawn") return "unsubscribed";',
                                           'basisOf(person) === "never") return "";'),
        "someone with an agent runs on": ('if (tagged(person, HAS_AGENT)) return "has an agent";', ""),
        "expired consent runs on": ('return expired(person, now) ? "consent ran out" : "";', 'return "";'),
        "a newer inquiry is not looked for": ('if (date && lasts(person, "implied inquiry", date)) await record',
                                              "if (false) await record"),
        "an inquiry writes over a yes": (' || current.startsWith("express")) return false;', ") return false;"),
        "an inquiry writes over a no": ('current === "withdrawn" || current.startsWith', "current.startsWith"),
        "a shorter basis replaces a longer one": (
            "return consentEnds(basis, date) > consentEnds(current, person.customConsentDate);", "return true;"),
        "a new client keeps the six month basis": ('await record(api, env, person, "implied business", started);', ""),
        "a lapsed lead gets a new basis": (
            '&& consentEnds("implied business", person.customConsentDate) >= new Date(started).getTime()', ""),
        "a long deal gets no business basis": (
            'consentEnds("implied business", person.customConsentDate) >=',
            'consentEnds("implied inquiry", person.customConsentDate) >='),
        "a client with nothing on file gets no basis": ("if ((!basis\n", "if ((false\n"),
        "a recorded no gets a business basis": ("if ((!basis\n", 'if ((!basis || basis === "none"\n'),
        "a recent inquiry gets no business basis": ('(basis === "implied inquiry" && recent)', "false"),
        "a recent purchase is not moved forward": ('"Active Listing" || recent)', '"Active Listing")'),
        "a new listing keeps the old purchase date": ('(seq.starts.stage === "Active Listing" || recent)', "recent"),
        "an old purchase gets a new date": ('(seq.starts.stage === "Active Listing" || recent)', "true"),
        "an unsubscribed client gets a basis": ('&& lasts(person, "implied business", started)) {', ") {"),
        "an old agent answer pauses the client plan":("if (tagged(person, HAS_AGENT)) {", "if (false) {"),
        "a client still waiting is swept": (' && !waiting.has(each.id)', ""),
        "a failed step is not counted": ('await bump(env, "failed")', 'await Promise.resolve()'),
        "older lead plans run on": (
            "await pausePlans(api, person.id, (other) => !older.has(other.actionPlanId) || other.id > row.id);", ""),
        "the owner's other plans are paused": ("!older.has(other.actionPlanId) || other.id", "other.id"),
        "newer plans are paused too": (" || other.id > row.id", ""),
        "a restarted plan is paused again": (
            'await db.prepare("INSERT INTO done (id) VALUES (?1)").bind(row.id).run();', ""),
        "only the newest page is swept": ('const saved = await getMeta(env, "sweep_next");', "const saved = null;"),
        "a refused plan stops the sweep": ("console.error(`plan ${row.id} not paused: ${error.message}`);",
                                           "throw error;"),
        "a refused record holds back the rest": ("if (!refused(error)) throw error;", "throw error;"),
        "a report every run": ("if (last && now - new Date(last) < 7 * DAY) return false;", ""),
        "the counts are never reset": (".bind(row.name, row.n)", ".bind(row.name, 0)"),
        "a deleted report contact is kept": ("if (!personId) await (await store(env))", "if (false) await (await store(env))"),
        "no task for what keeps failing": ("if (!row.tasked && row.tries + 1 >= TRIES_BEFORE_TASK", "if (false"),
        "a task on every try": ("if (!row.tasked && ", "if ("),
        "a waiting sign-in is kept for good": ('if (row.kind === "signin" && row.tasked && now', "if (false && now"),
        "an unsubscribe is given up": ('row.kind === "signin" && row.tasked && now', "row.tasked && now"),
        "a saved item stays queued": (
            'await db.prepare("DELETE FROM queue WHERE id = ?1").bind(row.id).run();\n      saved++;', "saved++;"),
    },
}


def run(job):
    target_name, name, (old, new) = job
    with tempfile.TemporaryDirectory() as folder:
        for file in FILES:
            source = HERE / file
            (shutil.copytree if source.is_dir() else shutil.copy)(source, pathlib.Path(folder, file))
        target = pathlib.Path(folder, target_name)
        text = target.read_text(encoding="utf-8")
        if text.count(old) != 1:
            return name + " (the line to break was not found once)"
        target.write_text(text.replace(old, new), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "unittest", "-f", *TESTS[target_name]], cwd=folder,
                              capture_output=True, timeout=900)
        return name if done.returncode == 0 else None


def main():
    wanted = sys.argv[1:] or list(MUTANTS)
    jobs = [(target, name, change) for target in wanted for name, change in MUTANTS[target].items()]
    with ThreadPoolExecutor(max_workers=4) as pool:
        survived = [name for name in pool.map(run, jobs) if name]
    print("%d of %d mutants caught" % (len(jobs) - len(survived), len(jobs)))
    for name in survived:
        print("survived: " + name)
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
