import java.io.IOException;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;

/** Adapts the stage 3 input and output formats to the typed planner. */
public final class ObjectOrientedPlanning {
    private static PlanningService.Request request(Properties input) {
        String id = identifier(input, "test_id");
        String zone = identifier(input, "zone_id");
        String aircraft = identifier(input, "uav_id");
        boolean interference = ProceduralAlgorithms.flag(ProceduralAlgorithms.required(input, "interference"));
        List<PlanningService.DocumentCheck> documents = new ArrayList<>();
        for (String value : ProceduralAlgorithms.required(input, "required_docs").split(",", -1)) {
            String type = ProceduralAlgorithms.identifier(value.trim());
            String prefix = "document." + type;
            boolean approved = ProceduralAlgorithms.flag(input.getProperty(prefix + ".approved", "false"));
            String expiryText = input.getProperty(prefix + ".expires", "");
            Instant expiry = approved && !expiryText.isEmpty() ? ProceduralAlgorithms.timestamp(expiryText) : null;
            documents.add(new PlanningService.DocumentCheck(type, approved, expiry));
        }
        return new PlanningService.Request(id, zone, aircraft, interference,
                ProceduralAlgorithms.identifiers(input.getProperty("adjacent_zones", "")), documents);
    }

    private static String identifier(Properties input, String key) {
        return ProceduralAlgorithms.identifier(ProceduralAlgorithms.required(input, key));
    }

    private static PlanningService.TimeSlot slot(String start, String end) {
        return new PlanningService.TimeSlot(ProceduralAlgorithms.timestamp(start), ProceduralAlgorithms.timestamp(end));
    }

    private static List<PlanningService.Booking> bookings(Path path) throws IOException {
        List<PlanningService.Booking> bookings = new ArrayList<>();
        for (String[] fields : ProceduralAlgorithms.readBookings(path)) {
            if (fields.length != 7) {
                throw new IllegalArgumentException("Booking must have 7 fields");
            }
            bookings.add(new PlanningService.Booking(
                    ProceduralAlgorithms.identifier(fields[0]), ProceduralAlgorithms.identifier(fields[1]),
                    ProceduralAlgorithms.identifier(fields[2]), slot(fields[3], fields[4]),
                    PlanningService.Status.valueOf(fields[5]), ProceduralAlgorithms.flag(fields[6])));
        }
        return bookings;
    }

    public static void main(String[] args) {
        try {
            boolean moved = args.length == 5 && args[2].equals("--move");
            if (args.length != 2 && !moved) {
                throw new IllegalArgumentException("Use: target.properties schedule.csv [--move start end]");
            }
            Properties input = new Properties();
            try (Reader reader = Files.newBufferedReader(Path.of(args[0]), StandardCharsets.UTF_8)) {
                input.load(reader);
            }
            PlanningService.TimeSlot original = slot(ProceduralAlgorithms.required(input, "start"),
                    ProceduralAlgorithms.required(input, "end"));
            PlanningService.TimeSlot candidate = moved ? slot(args[3], args[4]) : original;
            PlanningService.Request request = request(input);
            PlanningService.Result result = new PlanningService().evaluate(request, candidate, bookings(Path.of(args[1])));
            System.out.println("{\"test_id\":\"" + request.id
                    + "\",\"ready\":" + result.isReady()
                    + ",\"can_book\":" + result.canBook()
                    + ",\"document_failures\":" + ProceduralAlgorithms.jsonArray(result.documentFailures)
                    + ",\"conflicts\":" + ProceduralAlgorithms.jsonArray(result.conflicts) + "}");
        } catch (Exception e) {
            System.err.println("Input error: " + e.getMessage());
            System.exit(2);
        }
    }
}
