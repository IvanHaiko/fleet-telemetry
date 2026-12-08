package telemetry.flink;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import javax.security.sasl.Sasl;
import javax.security.sasl.SaslClient;
import org.apache.flink.kafka.shaded.org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.flink.kafka.shaded.org.apache.kafka.common.security.auth.AuthenticateCallbackHandler;
import org.apache.flink.kafka.shaded.org.apache.kafka.common.serialization.ByteArraySerializer;
import software.amazon.msk.auth.iam.internals.IAMSaslClientProvider;

/**
 * Offline check of the Managed Flink dependency jar; never contacts a broker or AWS.
 *
 * <p>Run with only that jar on the class path and placeholder credentials in the environment.
 * It establishes that (1) the relocated Kafka producer accepts the MSK IAM properties the job
 * uses, which loads the login module and instantiates the callback handler through the relocated
 * interface, and (2) a SASL client given that handler produces a signed AWS_MSK_IAM first message.
 * The broker's acceptance of that message is checked only against MSK itself.
 */
public final class MskIamProbe {
    private MskIamProbe() {}

    public static void main(String[] args) throws Exception {
        Properties properties = new Properties();
        properties.put("bootstrap.servers", "127.0.0.1:9");
        properties.put("security.protocol", "SASL_SSL");
        properties.put("sasl.mechanism", "AWS_MSK_IAM");
        properties.put("sasl.jaas.config", "software.amazon.msk.auth.iam.IAMLoginModule required;");
        properties.put("sasl.client.callback.handler.class", MskIamCallbackHandler.class.getName());
        properties.put("key.serializer", ByteArraySerializer.class.getName());
        properties.put("value.serializer", ByteArraySerializer.class.getName());
        try (KafkaProducer<byte[], byte[]> producer = new KafkaProducer<>(properties)) {
            producer.close(Duration.ZERO);
        }
        System.out.println("relocated_producer=constructed");

        AuthenticateCallbackHandler handler = new MskIamCallbackHandler();
        handler.configure(Map.of(), "AWS_MSK_IAM", List.of());
        IAMSaslClientProvider.initialize();
        SaslClient client =
                Sasl.createSaslClient(
                        new String[] {"AWS_MSK_IAM"},
                        null,
                        "kafka",
                        "b-1.probe.c2.kafka.eu-central-1.amazonaws.com",
                        Map.of(),
                        handler);
        if (client == null) {
            throw new IllegalStateException("no AWS_MSK_IAM SASL client");
        }
        String first = new String(client.evaluateChallenge(new byte[0]), StandardCharsets.UTF_8);
        if (!first.contains("\"action\":\"kafka-cluster:Connect\"")
                || !first.contains("\"x-amz-signature\":")) {
            throw new IllegalStateException("unsigned AWS_MSK_IAM first message");
        }
        handler.close();
        System.out.println("sasl_first_message=signed");
    }
}
