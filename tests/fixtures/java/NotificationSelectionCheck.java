package com.pioneer.notification_bridge;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Synthetic scenarios for NotificationSelection; run one by name, exit 1 with a reason on failure. */
public final class NotificationSelectionCheck {
    private static final Set<String> BANK = Collections.singleton("bank.app");

    private static NotificationSelection.Candidate candidate(
            String app, String key, boolean summary, String group, String title, String... bodies) {
        return new NotificationSelection.Candidate(
                app, key, 1_800_000_000_000L, summary, group, title,
                Arrays.asList(bodies));
    }

    private static String text(int length) {
        return "x".repeat(length);
    }

    private static void expect(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static List<String> bodies(NotificationSelection.Result result) {
        List<String> bodies = new ArrayList<>();
        for (Map<String, Object> entry : result.notifications) bodies.add((String) entry.get("body"));
        return bodies;
    }

    private static List<String> shownKeys(NotificationSelection.Result result) {
        List<String> keys = new ArrayList<>();
        for (Map<String, Object> entry : result.shown) keys.add((String) entry.get("key"));
        return keys;
    }

    private static NotificationSelection.Result select(
            Set<String> allowed, NotificationSelection.Candidate... items) throws Exception {
        return NotificationSelection.select(Arrays.asList(items), allowed);
    }

    static void run(String name) throws Exception {
        switch (name) {
            case "summary_over_children_is_dropped": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "s", true, "g", "Bank", "2 new messages"),
                        candidate("bank.app", "a", false, "g", "Bank", "first"),
                        candidate("bank.app", "b", false, "g", "Bank", "second"));
                expect(bodies(result).equals(Arrays.asList("first", "second")),
                        "expected one entry per child, got " + bodies(result));
                expect(result.skipped.isEmpty(), "nothing is skipped");
                return;
            }
            case "summary_listed_last_or_first_gives_the_same_result": {
                NotificationSelection.Result first = select(BANK,
                        candidate("bank.app", "s", true, "g", "Bank", "summary"),
                        candidate("bank.app", "a", false, "g", "Bank", "child"));
                NotificationSelection.Result last = select(BANK,
                        candidate("bank.app", "a", false, "g", "Bank", "child"),
                        candidate("bank.app", "s", true, "g", "Bank", "summary"));
                expect(bodies(first).equals(Collections.singletonList("child")), "first order");
                expect(bodies(last).equals(Collections.singletonList("child")), "last order");
                return;
            }
            case "summary_without_children_is_kept": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "s", true, "g", "Bank", "only a summary"));
                expect(bodies(result).equals(Collections.singletonList("only a summary")),
                        "a lone summary carries the text");
                return;
            }
            case "children_of_another_group_do_not_hide_a_summary": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "s2", true, "g2", "Bank", "other summary"),
                        candidate("bank.app", "a", false, "g1", "Bank", "child"));
                expect(bodies(result).equals(Arrays.asList("other summary", "child")),
                        "got " + bodies(result));
                return;
            }
            case "groups_are_scoped_to_their_app": {
                Set<String> both = new HashSet<>(Arrays.asList("bank.app", "shop.app"));
                NotificationSelection.Result result = select(both,
                        candidate("shop.app", "s", true, "g", "Shop", "shop summary"),
                        candidate("bank.app", "a", false, "g", "Bank", "bank child"));
                expect(bodies(result).equals(Arrays.asList("shop summary", "bank child")),
                        "a group name shared across apps must not hide a summary: " + bodies(result));
                return;
            }
            case "ungrouped_notifications_are_unaffected": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "a", false, null, "Bank", "one"),
                        candidate("bank.app", "b", false, null, "Bank", "two"));
                expect(bodies(result).equals(Arrays.asList("one", "two")), "got " + bodies(result));
                return;
            }
            case "unselected_apps_are_ignored_even_when_oversized": {
                NotificationSelection.Result result = select(BANK,
                        candidate("other.app", "a", false, null, "Other", text(5000)),
                        candidate("bank.app", "b", false, null, "Bank", "kept"));
                expect(bodies(result).equals(Collections.singletonList("kept")), "got " + bodies(result));
                expect(result.skipped.isEmpty(), "an unselected app is never reported");
                return;
            }
            case "oversized_body_is_skipped_and_the_rest_processed": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "a", false, null, "Bank", "before"),
                        candidate("bank.app", "big", false, null, "Bank", text(4097)),
                        candidate("bank.app", "c", false, null, "Bank", "after"));
                expect(bodies(result).equals(Arrays.asList("before", "after")), "got " + bodies(result));
                expect(result.skipped.size() == 1, "one skipped");
                Map<String, Object> skipped = result.skipped.get(0);
                expect(skipped.keySet().equals(new HashSet<>(Arrays.asList("app_id", "key"))),
                        "a skipped entry carries no content: " + skipped.keySet());
                expect("bank.app".equals(skipped.get("app_id")), "skipped app");
                expect(NotificationSelection.version("big", null).equals(skipped.get("key")),
                        "skipped key is the derived entry key");
                return;
            }
            case "oversized_title_is_skipped_once": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "big", false, null, text(4097), "line one", "line two"),
                        candidate("bank.app", "ok", false, null, "Bank", "kept"));
                expect(bodies(result).equals(Collections.singletonList("kept")), "got " + bodies(result));
                expect(result.skipped.size() == 1, "a bad title skips its notification once");
                return;
            }
            case "size_limit_is_inclusive": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "edge", false, null, text(4096), text(4096)),
                        candidate("bank.app", "over", false, null, "Bank", text(4097)));
                expect(result.notifications.size() == 1, "4096 characters are accepted");
                expect(result.skipped.size() == 1, "4097 characters are skipped");
                return;
            }
            case "oversized_line_skips_only_that_line": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "inbox", false, null, "Bank", "one", text(4097), "three"));
                expect(bodies(result).equals(Arrays.asList("one", "three")), "got " + bodies(result));
                expect(result.skipped.size() == 1, "one line skipped");
                expect(NotificationSelection.version("inbox", "1").equals(result.skipped.get(0).get("key")),
                        "the skipped key names the line");
                return;
            }
            case "keys_are_stable_and_distinct_per_line": {
                NotificationSelection.Result single = select(BANK,
                        candidate("bank.app", "k", false, null, "Bank", "one"));
                NotificationSelection.Result lines = select(BANK,
                        candidate("bank.app", "k", false, null, "Bank", "one", "two"));
                expect(NotificationSelection.version("k", null).equals(single.notifications.get(0).get("key")),
                        "a single-body key hashes the notification key alone");
                expect(NotificationSelection.version("k", "0").equals(lines.notifications.get(0).get("key")),
                        "line 0 key");
                expect(NotificationSelection.version("k", "1").equals(lines.notifications.get(1).get("key")),
                        "line 1 key");
                return;
            }
            case "entries_carry_the_bridge_fields": {
                Map<String, Object> entry = select(BANK,
                        candidate("bank.app", "k", false, null, "Bank", "Paid 5 EUR")).notifications.get(0);
                expect(entry.keySet().equals(new HashSet<>(Arrays.asList(
                        "app_id", "key", "posted", "posted_millis", "version", "title", "body"))),
                        "fields " + entry.keySet());
                expect(Long.valueOf(1_800_000_000L).equals(entry.get("posted")), "posted seconds");
                expect(Long.valueOf(1_800_000_000_000L).equals(entry.get("posted_millis")), "posted millis");
                expect(NotificationSelection.version("Bank", "Paid 5 EUR").equals(entry.get("version")),
                        "version");
                return;
            }
            case "version_digest_is_unchanged": {
                expect(NotificationSelection.version("a", "b").equals(
                        "0939177b544353e4ccf0d48ca5e1cc970bd85b4a35ad591b96f79ef41eff4aa3"),
                        "text digest");
                expect(NotificationSelection.version(null, null).equals(
                        "96a296d224f285c67bee93c30f8a309157f0daa35dc5b87e410b78630a09cfc7"),
                        "null digest");
                return;
            }
            case "shown_lists_every_emitted_entry": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "a", false, null, "Bank", "one"),
                        candidate("bank.app", "inbox", false, null, "Bank", "two", "three"));
                expect(result.shown.size() == result.notifications.size(), "one shown per entry");
                for (Map<String, Object> entry : result.notifications) {
                    Map<String, Object> identity = new HashMap<>();
                    for (String field : new String[] {"app_id", "key", "posted_millis"}) {
                        identity.put(field, entry.get(field));
                    }
                    expect(result.shown.contains(identity), "an emitted entry is not shown");
                }
                return;
            }
            case "shown_keeps_a_dropped_summary": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "s", true, "g", "Bank", "summary"),
                        candidate("bank.app", "a", false, "g", "Bank", "child"));
                expect(result.notifications.size() == 1, "the summary is not an entry");
                expect(shownKeys(result).equals(Arrays.asList(
                        NotificationSelection.version("s", null),
                        NotificationSelection.version("a", null))),
                        "the summary is still shown by Android");
                return;
            }
            case "shown_keeps_an_oversized_title_with_its_lines": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "big", false, null, text(4097), "line one", "line two"));
                expect(result.notifications.isEmpty(), "nothing is read");
                expect(new HashSet<>(shownKeys(result)).equals(new HashSet<>(Arrays.asList(
                        NotificationSelection.version("big", null),
                        NotificationSelection.version("big", "0"),
                        NotificationSelection.version("big", "1")))),
                        "the skipped key and every line key are shown");
                NotificationSelection.Result single = select(BANK,
                        candidate("bank.app", "one", false, null, text(4097), "body"));
                expect(shownKeys(single).equals(Collections.singletonList(
                        NotificationSelection.version("one", null))), "listed once");
                return;
            }
            case "shown_keeps_an_oversized_line": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "inbox", false, null, "Bank", "one", text(4097)));
                expect(result.notifications.size() == 1, "one line is read");
                expect(shownKeys(result).equals(Arrays.asList(
                        NotificationSelection.version("inbox", "0"),
                        NotificationSelection.version("inbox", "1"))),
                        "the oversized line is shown");
                return;
            }
            case "shown_ignores_unselected_apps": {
                NotificationSelection.Result result = select(BANK,
                        candidate("other.app", "a", false, null, "Other", "one"),
                        candidate("other.app", "b", false, null, text(4097), "two"));
                expect(result.shown.isEmpty(), "an unselected app is never reported");
                return;
            }
            case "shown_carries_no_content": {
                NotificationSelection.Result result = select(BANK,
                        candidate("bank.app", "s", true, "g", "Bank", "summary"),
                        candidate("bank.app", "a", false, "g", "Bank", "child"),
                        candidate("bank.app", "big", false, null, text(4097), "body"));
                expect(result.shown.size() == 3, "three occurrences");
                for (Map<String, Object> entry : result.shown) {
                    expect(entry.keySet().equals(new HashSet<>(Arrays.asList(
                            "app_id", "key", "posted_millis"))), "fields " + entry.keySet());
                    expect(Long.valueOf(1_800_000_000_000L).equals(entry.get("posted_millis")),
                            "posted millis");
                }
                return;
            }
            default:
                throw new AssertionError("unknown scenario " + name);
        }
    }

    public static void main(String[] args) throws Exception {
        try {
            run(args[0]);
        } catch (AssertionError error) {
            System.err.println(error.getMessage());
            System.exit(1);
        }
    }
}
