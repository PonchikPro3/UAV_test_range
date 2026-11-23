import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.function.BiPredicate;

/** Evaluates a candidate slot using the current documents and schedule. */
final class PlanningService {
    static final class TimeSlot {
        final Instant start;
        final Instant end;

        TimeSlot(Instant start, Instant end) {
            if (!start.isBefore(end)) {
                throw new IllegalArgumentException("start must precede end");
            }
            this.start = start;
            this.end = end;
        }

        boolean overlaps(TimeSlot other) {
            return start.isBefore(other.end) && other.start.isBefore(end);
        }
    }

    static final class DocumentCheck {
        final String type;
        private final boolean approved;
        private final Instant expiry;

        DocumentCheck(String type, boolean approved, Instant expiry) {
            this.type = type;
            this.approved = approved;
            this.expiry = expiry;
        }

        boolean covers(TimeSlot slot) {
            return approved && expiry != null && !expiry.isBefore(slot.end);
        }
    }

    static final class Request {
        final String id;
        final String zone;
        final String aircraft;
        final boolean interference;
        final Set<String> adjacentZones;
        final List<DocumentCheck> documents;

        Request(String id, String zone, String aircraft, boolean interference,
                Set<String> adjacentZones, List<DocumentCheck> documents) {
            this.id = id;
            this.zone = zone;
            this.aircraft = aircraft;
            this.interference = interference;
            this.adjacentZones = Set.copyOf(adjacentZones);
            this.documents = List.copyOf(documents);
        }
    }

    enum Status {
        PLANNED, APPROVED, RUNNING, CANCELLED, COMPLETED;

        boolean occupiesSlot() {
            return this != CANCELLED && this != COMPLETED;
        }
    }

    static final class Booking {
        final String id;
        final String zone;
        final String aircraft;
        final TimeSlot slot;
        final Status status;
        final boolean interference;

        Booking(String id, String zone, String aircraft, TimeSlot slot, Status status, boolean interference) {
            this.id = id;
            this.zone = zone;
            this.aircraft = aircraft;
            this.slot = slot;
            this.status = status;
            this.interference = interference;
        }
    }

    private enum ConflictRule {
        SAME_ZONE((request, booking) -> request.zone.equals(booking.zone)),
        SAME_UAV((request, booking) -> request.aircraft.equals(booking.aircraft)),
        ADJACENT_INTERFERENCE((request, booking) -> request.adjacentZones.contains(booking.zone)
                && (request.interference || booking.interference));

        final BiPredicate<Request, Booking> matches;

        ConflictRule(BiPredicate<Request, Booking> matches) {
            this.matches = matches;
        }
    }

    static final class Result {
        final List<String> documentFailures;
        final List<String> conflicts;

        Result(List<String> documentFailures, List<String> conflicts) {
            this.documentFailures = List.copyOf(documentFailures);
            this.conflicts = List.copyOf(conflicts);
        }

        boolean isReady() {
            return documentFailures.isEmpty();
        }

        boolean canBook() {
            return isReady() && conflicts.isEmpty();
        }
    }

    Result evaluate(Request request, TimeSlot candidate, List<Booking> bookings) {
        Objects.requireNonNull(candidate, "candidate");
        List<String> documentFailures = new ArrayList<>();
        for (DocumentCheck document : request.documents) {
            if (!document.covers(candidate)) {
                documentFailures.add(document.type);
            }
        }

        List<String> conflicts = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        ConflictRule[] rules = ConflictRule.values();
        for (Booking booking : bookings) {
            if (!seen.add(booking.id)) {
                throw new IllegalArgumentException("Duplicate test_id: " + booking.id);
            }
            if (booking.id.equals(request.id) || !booking.status.occupiesSlot() || !candidate.overlaps(booking.slot)) {
                continue;
            }

            List<String> reasons = new ArrayList<>();
            for (ConflictRule rule : rules) {
                if (rule.matches.test(request, booking)) {
                    reasons.add(rule.name());
                }
            }
            if (!reasons.isEmpty()) {
                conflicts.add(booking.id + ":" + String.join("+", reasons));
            }
        }
        return new Result(documentFailures, conflicts);
    }
}
