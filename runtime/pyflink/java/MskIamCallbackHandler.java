package telemetry.flink;

import java.util.List;
import java.util.Map;
import javax.security.auth.callback.Callback;
import javax.security.auth.callback.UnsupportedCallbackException;
import javax.security.auth.login.AppConfigurationEntry;
import org.apache.flink.kafka.shaded.org.apache.kafka.common.security.auth.AuthenticateCallbackHandler;
import software.amazon.msk.auth.iam.IAMClientCallbackHandler;

/**
 * MSK IAM authentication for the relocated Kafka client of the Flink SQL connector.
 *
 * <p>The pinned SQL connector relocates Kafka under {@code org.apache.flink.kafka.shaded}, so it
 * accepts only a callback handler that implements the relocated interface. aws-msk-iam-auth
 * implements the original one. This class implements the relocated interface and delegates every
 * call to the library's handler; the method signatures use only JDK types, so no Kafka value
 * crosses between the two namespaces. The library's handler and its SASL client need the original
 * Kafka interface and one exception class, which the dependency jar supplies from kafka-clients.
 * The connector jar, including the ADR-0023 enumerator backport, stays byte-for-byte the one the
 * local version runs.
 */
public final class MskIamCallbackHandler implements AuthenticateCallbackHandler {
    private final IAMClientCallbackHandler delegate = new IAMClientCallbackHandler();

    @Override
    public void configure(
            Map<String, ?> configs,
            String saslMechanism,
            List<AppConfigurationEntry> jaasConfigEntries) {
        delegate.configure(configs, saslMechanism, jaasConfigEntries);
    }

    @Override
    public void handle(Callback[] callbacks) throws java.io.IOException, UnsupportedCallbackException {
        delegate.handle(callbacks);
    }

    @Override
    public void close() {
        delegate.close();
    }
}
