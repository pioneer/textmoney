package com.pioneer.notification_bridge;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Chooses which active notifications become entries of one manual check.
 *
 * <p>It also reports what Android shows for the allowed apps, left out or not, so a check can
 * tell what was removed.
 *
 * <p>This class has no Android dependency so the regular test suite can compile and run it
 * with a plain JDK. It never logs, and a skipped notification reports only its app and key.
 */
final class NotificationSelection {
    static final int MAX_TEXT_LENGTH = 4096;

    /** One active notification, reduced to what selection needs. */
    static final class Candidate {
        final String appId;
        final String key;
        final long postTime;
        final boolean groupSummary;
        /** The notification's group key, or null when it is not grouped. */
        final String group;
        final String title;
        /** One body per entry; a single null body means the notification has no text. */
        final List<String> bodies;

        Candidate(
                String appId,
                String key,
                long postTime,
                boolean groupSummary,
                String group,
                String title,
                List<String> bodies) {
            this.appId = appId;
            this.key = key;
            this.postTime = postTime;
            this.groupSummary = groupSummary;
            this.group = group;
            this.title = title;
            this.bodies = bodies;
        }
    }

    /**
     * Entries ready for the Python bridge, the notifications left out as too large, and the
     * occurrences Android shows, without content.
     */
    static final class Result {
        final List<Map<String, Object>> notifications = new ArrayList<>();
        final List<Map<String, Object>> skipped = new ArrayList<>();
        final List<Map<String, Object>> shown = new ArrayList<>();
    }

    private NotificationSelection() {}

    static Result select(List<Candidate> candidates, Set<String> allowed)
            throws NoSuchAlgorithmException {
        Set<String> groupsWithChildren = new HashSet<>();
        for (Candidate item : candidates) {
            if (allowed.contains(item.appId) && !item.groupSummary && item.group != null) {
                groupsWithChildren.add(groupIdentity(item));
            }
        }
        Result result = new Result();
        for (Candidate item : candidates) {
            if (!allowed.contains(item.appId)) continue;
            // Before anything is left out: what is not read must not look removed.
            List<String> keys = entryKeys(item);
            for (String key : keys) result.shown.add(shown(item, key));
            // Android adds a summary over bundled notifications; the children carry the text.
            if (item.groupSummary && groupsWithChildren.contains(groupIdentity(item))) continue;
            if (tooLarge(item.title)) {
                String whole = version(item.key, null);
                if (!keys.contains(whole)) result.shown.add(shown(item, whole));
                result.skipped.add(skipped(item.appId, whole));
                continue;
            }
            for (int index = 0; index < item.bodies.size(); index++) {
                String body = item.bodies.get(index);
                String key = keys.get(index);
                if (tooLarge(body)) {
                    result.skipped.add(skipped(item.appId, key));
                    continue;
                }
                Map<String, Object> value = new HashMap<>();
                value.put("app_id", item.appId);
                value.put("key", key);
                value.put("posted", item.postTime / 1000);
                value.put("posted_millis", item.postTime);
                value.put("version", version(item.title, body));
                value.put("title", item.title);
                value.put("body", body);
                result.notifications.add(value);
            }
        }
        return result;
    }

    /** One key per body. */
    private static List<String> entryKeys(Candidate item) throws NoSuchAlgorithmException {
        List<String> keys = new ArrayList<>();
        for (int index = 0; index < item.bodies.size(); index++) {
            // Stored notifications are identified by this key; keep its derivation stable.
            keys.add(
                    version(
                            item.key,
                            item.bodies.size() == 1 ? null : Integer.toString(index)));
        }
        return keys;
    }

    private static boolean tooLarge(String text) {
        return text != null && text.length() > MAX_TEXT_LENGTH;
    }

    private static Map<String, Object> skipped(String appId, String key) {
        Map<String, Object> value = new HashMap<>();
        value.put("app_id", appId);
        value.put("key", key);
        return value;
    }

    private static Map<String, Object> shown(Candidate item, String key) {
        Map<String, Object> value = new HashMap<>();
        value.put("app_id", item.appId);
        value.put("key", key);
        value.put("posted_millis", item.postTime);
        return value;
    }

    private static String groupIdentity(Candidate item) {
        return item.appId + "\n" + (item.group == null ? "" : item.group);
    }

    static String version(String title, String body) throws NoSuchAlgorithmException {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        for (String field : new String[] {title, body}) {
            if (field == null) {
                digest.update((byte) 0);
            } else {
                byte[] bytes = field.getBytes(StandardCharsets.UTF_8);
                digest.update((byte) 1);
                digest.update(
                        new byte[] {
                            (byte) (bytes.length >>> 24), (byte) (bytes.length >>> 16),
                            (byte) (bytes.length >>> 8), (byte) bytes.length
                        });
                digest.update(bytes);
            }
        }
        StringBuilder encoded = new StringBuilder();
        for (byte value : digest.digest()) encoded.append(String.format("%02x", value & 0xff));
        return encoded.toString();
    }
}
