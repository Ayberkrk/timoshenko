import json
import math
from types import SimpleNamespace

import pytest

import timoshenko as tm
from timoshenko.csv_source import CSVSourceError
from timoshenko.sensorthings import SensorThingsSourceError


def session(window=64, **kwargs):
    return tm.MonitoringSession(
        tm.Structure([1.0e5], [2.0e8]),
        sensor_ids=["a"],
        units=["g"],
        sampling_hz=100.0,
        window_samples=window,
        hop_samples=window,
        **kwargs,
    )


def write_long_csv(path, rows=40):
    lines = ["timestamp,sensor_id,name,unit,value,quality,asset_id"]
    for index in range(rows):
        lines.append(f"{index / 100.0},a,acc,g,{math.sin(index / 2.0)},good,")
    path.write_text("\n".join(lines) + "\n")


def test_csv_source_batches_with_stable_ids(tmp_path):
    path = tmp_path / "obs.csv"
    write_long_csv(path)
    source = tm.CSVObservationSource(path, batch_size=16)
    ids = []
    for _ in range(2):
        source.open()
        batches = []
        while (item := source.read_batch()) is not None:
            batches.append(item)
        source.close()
        ids.append([b.batch_id for b in batches])
        assert [b.count for b in batches] == [16, 16, 8]
    assert (
        ids[0]
        == ids[1]
        == ["csv:obs.csv:rows:1-16", "csv:obs.csv:rows:17-32", "csv:obs.csv:rows:33-40"]
    )


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("2024-01-01T00:00:00,a,acc,g,1.0,good,", "timezone"),
        ("0.1,a,acc,g,abc,good,", "invalid observation"),
        ("0.1,a,acc,g,1.0,maybe,", "quality"),
        ("0.1,a,acc,g,1.0,good,,extra", "more fields"),
    ],
)
def test_csv_source_rejects_bad_rows(tmp_path, row, message):
    path = tmp_path / "bad.csv"
    path.write_text("timestamp,sensor_id,name,unit,value,quality,asset_id\n" + row + "\n")
    source = tm.CSVObservationSource(path)
    source.open()
    with pytest.raises(CSVSourceError, match=message):
        source.read_batch()
    source.close()


def test_csv_source_accepts_zulu_iso_timestamps(tmp_path):
    path = tmp_path / "iso.csv"
    path.write_text("timestamp,sensor_id,unit,value\n2024-01-01T00:00:00Z,a,g,1.5\n")
    source = tm.CSVObservationSource(
        path, name_column=None, quality_column=None, asset_id_column=None
    )
    source.open()
    item = source.read_batch().observations[0]
    assert item.timestamp == 1704067200.0
    assert item.name == "a"
    source.close()


class ListSource:
    def __init__(self, batches, fail_at=None):
        self.batches, self.fail_at = list(batches), fail_at
        self.opened = self.closed = 0
        self.acked = []

    def open(self):
        self.opened += 1

    def read_batch(self):
        if self.fail_at is not None and not self.batches[: self.fail_at]:
            raise OSError("link down")
        return self.batches.pop(0) if self.batches else None

    def close(self):
        self.closed += 1

    def acknowledge(self, batch, result):
        self.acked.append(batch.batch_id)


def obs_batch(start, count, batch_id):
    return tm.ObservationBatch(
        [
            tm.Observation("a", "a", "g", math.sin(i), timestamp=i / 100.0)
            for i in range(start, start + count)
        ],
        batch_id=batch_id,
        source_id="src",
    )


def test_runner_ingests_acknowledges_and_closes():
    source = ListSource([obs_batch(0, 32, "b1"), obs_batch(32, 32, "b2")])
    with tm.SessionRunner(source, session()) as runner:
        results = list(runner)
    assert [r.accepted_count for r in results] == [32, 32]
    assert results[-1].status == "analyzed"
    assert source.acked == ["b1", "b2"]
    assert (source.opened, source.closed) == (1, 1)


def test_runner_closes_source_on_read_error_and_early_exit():
    failing = ListSource([], fail_at=0)
    with pytest.raises(OSError, match="link down"), tm.SessionRunner(failing, session()) as runner:
        list(runner)
    assert failing.closed == 1
    partial = ListSource([obs_batch(0, 8, "b1"), obs_batch(8, 8, "b2")])
    with tm.SessionRunner(partial, session(), max_batches=1) as runner:
        assert len(list(runner)) == 1
    assert partial.closed == 1
    assert partial.batches


def test_runner_requires_context_manager():
    runner = tm.SessionRunner(ListSource([]), session())
    with pytest.raises(RuntimeError):
        list(runner)


def test_runner_validates_session_source_and_batch_limit():
    with pytest.raises(TypeError, match="session must be a MonitoringSession"):
        tm.SessionRunner(ListSource([]), object())
    with pytest.raises(TypeError, match="source must provide callable"):
        tm.SessionRunner(object(), session())

    class NonCallableSource:
        open = None
        read_batch = 1
        close = None

    with pytest.raises(TypeError, match="source must provide callable"):
        tm.SessionRunner(NonCallableSource(), session())
    for invalid in (True, 1.5, 0, -1):
        with pytest.raises(ValueError, match="max_batches must be a positive integer"):
            tm.SessionRunner(ListSource([]), session(), max_batches=invalid)


def test_runner_rejects_reentrant_context_and_iteration():
    source = ListSource([obs_batch(0, 8, "b1"), obs_batch(8, 8, "b2")])
    runner = tm.SessionRunner(source, session())
    with runner:
        with pytest.raises(RuntimeError, match="already active"):
            runner.__enter__()
        iterator = iter(runner)
        next(iterator)
        with pytest.raises(RuntimeError, match="one active iteration"):
            next(iter(runner))
        iterator.close()
    assert (source.opened, source.closed) == (1, 1)


def test_runner_cleans_up_after_open_failure_and_preserves_primary_error():
    class OpenAndCloseFailure:
        def open(self):
            raise OSError("open failed")

        def read_batch(self):
            return None

        def close(self):
            raise RuntimeError("close failed")

    runner = tm.SessionRunner(OpenAndCloseFailure(), session())
    with pytest.raises(OSError, match="open failed") as captured, runner:
        pytest.fail("open should fail before the context is entered")
    if hasattr(captured.value, "__notes__"):
        assert any("cleanup after open failure" in note for note in captured.value.__notes__)


def test_runner_close_failure_is_raised_or_attached_to_body_error():
    class CloseFailure(ListSource):
        def close(self):
            raise RuntimeError("close failed")

    with (
        pytest.raises(RuntimeError, match="close failed"),
        tm.SessionRunner(CloseFailure([]), session()),
    ):
        pass

    with (
        pytest.raises(ValueError, match="body failed") as captured,
        tm.SessionRunner(CloseFailure([]), session()),
    ):
        raise ValueError("body failed")
    if hasattr(captured.value, "__notes__"):
        assert any("also failed" in note for note in captured.value.__notes__)


def test_runner_rejects_invalid_batches_and_propagates_acknowledgement_errors():
    with (
        pytest.raises(TypeError, match="must return ObservationBatch or None"),
        tm.SessionRunner(ListSource(["not a batch"]), session()) as runner,
    ):
        list(runner)

    class AckFailure(ListSource):
        def acknowledge(self, batch, result):
            raise OSError("acknowledgement failed")

    source = AckFailure([obs_batch(0, 8, "b1")])
    with (
        pytest.raises(OSError, match="acknowledgement failed"),
        tm.SessionRunner(source, session()) as runner,
    ):
        list(runner)
    assert source.closed == 1


class GoodPlugin:
    name = "demo"
    api_version = tm.PLUGIN_API_VERSION

    def register(self, registry):
        registry.register_source("list", lambda **config: ListSource([]))


def test_plugin_registry_contract():
    registry = tm.PluginRegistry()
    registry.register(GoodPlugin())
    assert registry.source_names == ("list",)
    assert isinstance(registry.create_source("LIST"), ListSource)
    with pytest.raises(tm.PluginError):
        registry.register(GoodPlugin())
    old = GoodPlugin()
    old.name, old.api_version = "old", "0"
    with pytest.raises(tm.PluginCompatibilityError):
        registry.register(old)
    clash = GoodPlugin()
    clash.name = "clash"
    with pytest.raises(tm.PluginError):
        registry.register(clash)
    with pytest.raises(KeyError):
        registry.create_source("missing")


def test_failed_plugin_registration_is_not_partially_visible():
    class Partial(GoodPlugin):
        name = "partial"

        def register(self, registry):
            registry.register_source("first", lambda: None)
            raise RuntimeError("boom")

    registry = tm.PluginRegistry()
    with pytest.raises(tm.PluginLoadError):
        registry.register(Partial())
    assert registry.source_names == ()
    assert registry.installed_plugins == ()


def test_installed_entry_points_load():
    registry = tm.PluginRegistry.load_entry_points()
    assert {"mqtt", "sensorthings"} <= set(registry.source_names)


class FakePaho:
    def __init__(
        self,
        backlog=(),
        *,
        connect_result=0,
        reason_code=0,
        subscribe_result=0,
        ack_result=0,
        notify_connect=True,
    ):
        self.connect_result = connect_result
        self.reason_code = reason_code
        self.subscribe_result = subscribe_result
        self.ack_result = ack_result
        self.notify_connect = notify_connect
        self.loop_started = self.loop_stopped = self.disconnected = False
        self.acks, self.subscriptions = [], []
        self.on_connect = self.on_message = None
        self.backlog = list(backlog)

    def username_pw_set(self, username, password):
        self.credentials = (username, password)

    def tls_set(self):
        self.tls = True

    def connect(self, host, port, keepalive):
        self.connection = (host, port, keepalive)
        return self.connect_result

    def loop_start(self):
        self.loop_started = True
        if self.notify_connect:
            self.on_connect(self, None, {}, self.reason_code, None)
        for args, kwargs in self.backlog:
            self.deliver(*args, **kwargs)

    def loop_stop(self):
        self.loop_stopped = True

    def disconnect(self):
        self.disconnected = True

    def subscribe(self, topic, qos):
        self.subscriptions.append((topic, qos))
        return self.subscribe_result, 1

    def ack(self, mid, qos):
        self.acks.append(mid)
        return self.ack_result

    def deliver(self, mid, payload, *, retain=False, qos=1):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.on_message(self, None, SimpleNamespace(mid=mid, qos=qos, retain=retain, payload=body))


def mqtt_payload(batch_id, start, count):
    return {
        "schema_version": 1,
        "source_id": "gateway",
        "batch_id": batch_id,
        "observations": [
            {
                "sensor_id": "a",
                "name": "a",
                "unit": "g",
                "value": math.sin(i),
                "timestamp": i / 100.0,
            }
            for i in range(start, start + count)
        ],
    }


def test_mqtt_acknowledges_after_ingest_and_skips_retained():
    client = FakePaho(
        backlog=[
            ((1, mqtt_payload("old", 0, 4)), {"retain": True}),
            ((2, mqtt_payload("b1", 0, 32)), {}),
            ((3, mqtt_payload("b2", 32, 32)), {}),
        ]
    )
    source = tm.MqttObservationSource(
        host="broker", topic="site/acc", client_id="c1", client_factory=lambda: client
    )
    acks_seen_during_ingest = []

    class Watching(tm.MonitoringSession):
        def ingest(self, batch):
            acks_seen_during_ingest.append(list(client.acks))
            return super().ingest(batch)

    watched = Watching(
        tm.Structure([1e5], [2e8]),
        sensor_ids=["a"],
        units=["g"],
        sampling_hz=100.0,
        window_samples=64,
    )
    with tm.SessionRunner(source, watched, max_batches=2) as runner:
        results = list(runner)
    assert client.subscriptions == [("site/acc", 1)]
    assert source.retained_drop_count == 1
    assert [r.accepted_count for r in results] == [32, 32]
    assert acks_seen_during_ingest == [[1], [1, 2]]
    assert client.acks == [1, 2, 3]


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        {"schema_version": 2, "source_id": "g", "batch_id": "b", "observations": [{}]},
        {
            "schema_version": 1,
            "source_id": "g",
            "batch_id": "b",
            "observations": [{"sensor_id": "a", "name": "a", "unit": "g", "value": 1}],
        },
    ],
    ids=["garbage", "schema", "no-timestamp"],
)
def test_mqtt_invalid_payload_surfaces_as_error(payload):
    client = FakePaho()
    source = tm.MqttObservationSource(
        host="broker", topic="t", client_id="c", client_factory=lambda: client
    )
    source.open()
    client.deliver(1, payload)
    with pytest.raises(tm.MQTTSourceError):
        source.read_batch()
    source.close()


def test_mqtt_queue_overflow_is_not_silent():
    client = FakePaho()
    source = tm.MqttObservationSource(
        host="b", topic="t", client_id="c", queue_capacity=1, client_factory=lambda: client
    )
    source.open()
    client.deliver(1, mqtt_payload("b1", 0, 2))
    client.deliver(2, mqtt_payload("b2", 2, 2))
    # Fail fast: the queued, unacknowledged b1 is left for broker redelivery.
    with pytest.raises(tm.MQTTSourceError, match="queue is full"):
        source.read_batch()
    assert client.acks == []


def test_mqtt_configuration_validation():
    with pytest.raises(ValueError, match="topic filters are not accepted"):
        tm.MqttObservationSource(host="b", topic="site/#", client_id="c")
    with pytest.raises(ValueError, match="a stable client_id is required"):
        tm.MqttObservationSource(host="b", topic="t")
    with pytest.raises(ValueError, match="username is required when password is supplied"):
        tm.MqttObservationSource(host="b", topic="t", client_id="c", password="x")


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"port": 0}, "port must be in 1..65535"),
        ({"port": 65536}, "port must be in 1..65535"),
        ({"qos": -1}, "qos must be 0, 1, or 2"),
        ({"qos": 3}, "qos must be 0, 1, or 2"),
        ({"keepalive_s": 0}, "must be positive"),
        ({"queue_capacity": 0}, "must be positive"),
        ({"max_payload_bytes": 0}, "must be positive"),
        ({"connect_timeout_s": 0}, "must be finite and positive"),
        ({"connect_timeout_s": -1}, "must be finite and positive"),
        ({"connect_timeout_s": math.inf}, "must be finite and positive"),
        ({"connect_timeout_s": -math.inf}, "must be finite and positive"),
        ({"connect_timeout_s": math.nan}, "must be finite and positive"),
    ],
)
def test_mqtt_rejects_invalid_numeric_configuration(options, message):
    with pytest.raises(ValueError, match=message):
        tm.MqttObservationSource(host="broker", topic="t", client_id="c", **options)


def test_mqtt_credentials_tls_and_duplicate_open():
    client = FakePaho()
    source = tm.MqttObservationSource(
        host="broker",
        topic="t",
        port=8883,
        qos=2,
        keepalive_s=30,
        client_id="c",
        username="test-user",
        password="synthetic-password",
        tls=True,
        client_factory=lambda: client,
    )
    source.open()
    try:
        assert client.credentials == ("test-user", "synthetic-password")
        assert client.tls is True
        assert client.connection == ("broker", 8883, 30)
        assert client.subscriptions == [("t", 2)]
        with pytest.raises(RuntimeError, match="already open"):
            source.open()
    finally:
        source.close()
    assert client.disconnected
    assert client.loop_stopped
    source.close()  # Closing an already-closed source is harmless.


@pytest.mark.parametrize(
    ("options", "exception", "message", "started"),
    [
        ({"connect_result": 7}, tm.MQTTSourceError, "connect returned error code 7", False),
        ({"reason_code": 5}, tm.MQTTSourceError, "broker rejected the connection: 5", True),
        ({"subscribe_result": 4}, tm.MQTTSourceError, "subscribe returned error code 4", True),
        ({"notify_connect": False}, TimeoutError, "timed out waiting for MQTT subscription", True),
    ],
)
def test_mqtt_open_failure_cleans_up(options, exception, message, started):
    client = FakePaho(**options)
    source = tm.MqttObservationSource(
        host="broker",
        topic="t",
        client_id="c",
        connect_timeout_s=0.001,
        client_factory=lambda: client,
    )
    with pytest.raises(exception, match=message):
        source.open()
    assert client.disconnected
    assert client.loop_started is started
    assert client.loop_stopped is started
    with pytest.raises(RuntimeError, match="must be opened before reading"):
        source.read_batch()


def test_mqtt_read_requires_open():
    source = tm.MqttObservationSource(host="broker", topic="t", client_id="c")
    with pytest.raises(RuntimeError, match="must be opened before reading"):
        source.read_batch()


@pytest.mark.parametrize(
    ("payload", "options", "message"),
    [
        (mqtt_payload("large", 0, 4097), {}, "at most 4096 observations"),
        (b"12345", {"max_payload_bytes": 4}, "payload exceeded 4 bytes"),
        (
            {"schema_version": 1, "source_id": "g", "batch_id": "b", "observations": []},
            {},
            "non-empty observations list are required",
        ),
    ],
)
def test_mqtt_callback_failure_is_preserved(payload, options, message):
    client = FakePaho()
    source = tm.MqttObservationSource(
        host="broker", topic="t", client_id="c", client_factory=lambda: client, **options
    )
    source.open()
    try:
        client.deliver(1, payload)
        # A subsequent callback must not hide the first error or acknowledge a batch.
        client.deliver(2, mqtt_payload("later", 0, 1))
        with pytest.raises(tm.MQTTSourceError, match=message):
            source.read_batch()
        assert client.acks == []
    finally:
        source.close()


def test_mqtt_retained_acknowledgement_failure_surfaces():
    client = FakePaho(ack_result=9)
    source = tm.MqttObservationSource(
        host="broker", topic="t", client_id="c", client_factory=lambda: client
    )
    source.open()
    try:
        client.deliver(1, mqtt_payload("retained", 0, 1), retain=True)
        with pytest.raises(tm.MQTTSourceError, match="retained message failed with code 9"):
            source.read_batch()
        assert client.acks == [1]
        assert source.retained_drop_count == 1
    finally:
        source.close()


def test_mqtt_acknowledge_unknown_batch():
    client = FakePaho()
    source = tm.MqttObservationSource(
        host="broker", topic="t", client_id="c", client_factory=lambda: client
    )
    source.open()
    try:
        batch = tm.ObservationBatch([], source_id="gateway", batch_id="unknown")
        result = session().ingest(batch)
        with pytest.raises(
            tm.MQTTSourceError, match="no pending MQTT delivery for batch 'unknown'"
        ):
            source.acknowledge(batch, result)
        assert client.acks == []
    finally:
        source.close()


@pytest.mark.parametrize("closed", [False, True])
def test_mqtt_acknowledgement_failure(closed):
    client = FakePaho(ack_result=6)
    source = tm.MqttObservationSource(
        host="broker", topic="t", client_id="c", client_factory=lambda: client
    )
    source.open()
    try:
        client.deliver(1, mqtt_payload("b1", 0, 1))
        batch = source.read_batch()
        result = session().ingest(batch)
        if closed:
            source.close()
        message = "after source close" if closed else "acknowledgement failed with code 6"
        with pytest.raises(tm.MQTTSourceError, match=message):
            source.acknowledge(batch, result)
        if closed:
            assert client.acks == []
        else:
            assert client.acks == [1]
            # Failed acknowledgements remain pending and can be retried.
            client.ack_result = 0
            source.acknowledge(batch, result)
            assert client.acks == [1, 1]
            with pytest.raises(tm.MQTTSourceError, match="no pending MQTT delivery"):
                source.acknowledge(batch, result)
    finally:
        source.close()


def sensorthings_page(start, count, next_link=None):
    document = {
        "value": [
            {
                "@iot.id": i,
                "phenomenonTime": f"2024-01-01T00:00:{i:02d}Z",
                "result": float(i),
                "parameters": {"ok": i != 3},
            }
            for i in range(start, start + count)
        ]
    }
    if next_link:
        document["@iot.nextLink"] = next_link
    return json.dumps(document).encode()


def test_sensorthings_follows_same_origin_pagination_opaquely():
    base = "https://sta.example.org/v1.1/Datastreams(7)/Observations"
    next_url = "https://sta.example.org/v1.1/Datastreams(7)/Observations?$skip=5&$top=5&weird=%20"
    pages = {base: sensorthings_page(0, 5, next_url), next_url: sensorthings_page(5, 5)}
    requested = []

    def fetch(request, timeout, limit):
        requested.append((request.full_url, request.get_header("Authorization")))
        return pages[request.full_url]

    source = tm.SensorThingsObservationSource(
        base, sensor_id="s", unit="g", bearer_token="t0k", quality_parameter="ok", fetcher=fetch
    )
    source.open()
    first, second, end = source.read_batch(), source.read_batch(), source.read_batch()
    assert end is None
    assert [url for url, _ in requested] == [base, next_url]
    assert all(auth == "Bearer t0k" for _, auth in requested)
    assert [o.quality for o in first.observations] == [True, True, True, False, True]
    assert second.observations[0].timestamp == 1704067205.0
    assert first.batch_id != second.batch_id


def test_sensorthings_rejects_cross_origin_next_link_and_bad_results():
    base = "https://sta.example.org/Observations"
    source = tm.SensorThingsObservationSource(
        base,
        sensor_id="s",
        unit="g",
        default_quality=True,
        fetcher=lambda request, timeout, limit: sensorthings_page(
            0, 1, "https://evil.example.com/next"
        ),
    )
    source.open()
    with pytest.raises(SensorThingsSourceError, match="origin"):
        source.read_batch()
    bad = tm.SensorThingsObservationSource(
        base,
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: json.dumps(
            {"value": [{"phenomenonTime": "2024-01-01T00:00:00Z", "result": "7"}]}
        ).encode(),
    )
    bad.open()
    with pytest.raises(SensorThingsSourceError, match="scalar"):
        bad.read_batch()


def test_sensorthings_quality_defaults_to_unknown_false():
    source = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: sensorthings_page(0, 2),
    )
    source.open()
    assert [o.quality for o in source.read_batch().observations] == [False, False]


class _Server:
    def __init__(self, handler):
        from http.server import HTTPServer
        import threading

        self.server = HTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _handlers(seen, location):
    from http.server import BaseHTTPRequestHandler

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            body = json.dumps(
                {"value": [{"phenomenonTime": "2024-01-01T00:00:00Z", "result": 1.0}]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/moved"):
                return Target.do_GET(self)
            self.send_response(302)
            self.send_header("Location", location())
            self.end_headers()

        def log_message(self, format, *args):
            pass

    return Target, Redirect


def test_sensorthings_refuses_cross_origin_redirect_without_sending_token():
    seen = []
    target_handler, _ = _handlers(seen, lambda: "")
    other = _Server(target_handler)
    _, redirect_handler = _handlers(seen, lambda: f"http://127.0.0.1:{other.port}/collect")
    configured = _Server(redirect_handler)
    try:
        source = tm.SensorThingsObservationSource(
            f"http://127.0.0.1:{configured.port}/Observations",
            sensor_id="s",
            unit="g",
            bearer_token="secret",
        )
        source.open()
        with pytest.raises(SensorThingsSourceError, match="redirect"):
            source.read_batch()
        assert seen == []
    finally:
        other.close()
        configured.close()


def test_sensorthings_follows_same_origin_redirect():
    seen = []
    holder = {}
    _, redirect_handler = _handlers(seen, lambda: f"http://127.0.0.1:{holder['port']}/moved")
    server = _Server(redirect_handler)
    holder["port"] = server.port
    try:
        source = tm.SensorThingsObservationSource(
            f"http://127.0.0.1:{server.port}/Observations",
            sensor_id="s",
            unit="g",
            bearer_token="secret",
            default_quality=True,
        )
        source.open()
        assert source.read_batch().count == 1
        assert seen == [("/moved", "Bearer secret")]
    finally:
        server.close()


def test_sensorthings_origin_treats_default_port_as_same_origin():
    from timoshenko.sensorthings import _origin

    assert _origin("https://STA.example.org/a") == _origin("https://sta.example.org:443/b")
    assert _origin("http://sta.example.org/a") != _origin("https://sta.example.org/a")


@pytest.mark.parametrize(
    ("url", "options", "message"),
    [
        ("", {}, "observations_url must be non-empty"),
        ("/Observations", {}, "must be absolute HTTP"),
        ("https://user:secret@sta.example.org/Observations", {}, "embedded credentials"),
        ("https://sta.example.org/Observations#fragment", {}, "fragments"),
        ("https://sta.example.org:bad/Observations", {}, "invalid port"),
        ("https://sta.example.org/Observations", {"sensor_id": " "}, "sensor_id and unit"),
        ("https://sta.example.org/Observations", {"unit": " "}, "sensor_id and unit"),
        ("https://sta.example.org/Observations", {"timeout_s": 0}, "timeout_s"),
        ("https://sta.example.org/Observations", {"timeout_s": math.nan}, "timeout_s"),
        (
            "https://sta.example.org/Observations",
            {"max_response_bytes": True},
            "max_response_bytes",
        ),
        ("https://sta.example.org/Observations", {"max_response_bytes": 0}, "max_response_bytes"),
        (
            "https://sta.example.org/Observations",
            {"max_observations_per_page": 1.5},
            "max_observations_per_page",
        ),
        (
            "https://sta.example.org/Observations",
            {"max_observations_per_page": 65_537},
            "max_observations_per_page",
        ),
        ("https://sta.example.org/Observations", {"bearer_token": " "}, "bearer_token"),
        ("https://sta.example.org/Observations", {"default_quality": 1}, "default_quality"),
        ("https://sta.example.org/Observations", {"quality_parameter": " "}, "quality_parameter"),
        ("https://sta.example.org/Observations", {"name": " "}, "name must be non-empty"),
        ("https://sta.example.org/Observations", {"source_id": " "}, "source_id must be non-empty"),
    ],
)
def test_sensorthings_constructor_rejects_invalid_configuration(url, options, message):
    arguments = {"sensor_id": "s", "unit": "g"}
    arguments.update(options)
    with pytest.raises(ValueError, match=message):
        tm.SensorThingsObservationSource(url, **arguments)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"not json", "invalid SensorThings observation page"),
        (b"\xff", "invalid SensorThings observation page"),
        (json.dumps([]).encode(), "response must be a JSON object"),
        (json.dumps({"value": None}).encode(), "response must be a JSON object"),
        (
            json.dumps(
                {"value": [{"result": 1, "phenomenonTime": "2024-01-01T00:00:00Z"}] * 2}
            ).encode(),
            "more than 1 observations",
        ),
        (json.dumps({"value": [], "@iot.nextLink": " "}).encode(), "nextLink must be a non-empty"),
        (json.dumps({"value": [], "@iot.nextLink": 3}).encode(), "nextLink must be a non-empty"),
        (
            json.dumps({"value": [], "@iot.nextLink": "/relative"}).encode(),
            "invalid SensorThings observation page",
        ),
    ],
)
def test_sensorthings_rejects_malformed_or_oversized_pages(payload, message):
    source = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        max_observations_per_page=1,
        fetcher=lambda request, timeout, limit: payload,
    )
    source.open()
    with pytest.raises(SensorThingsSourceError, match=message):
        source.read_batch()


@pytest.mark.parametrize(
    ("phenomenon_time", "message"),
    [
        (None, "phenomenonTime"),
        ("", "phenomenonTime"),
        ("2024-01-01T00:00:00", "phenomenonTime"),
        ("2024-01-01/2024-01-02", "phenomenonTime"),
        ("not-a-time", "invalid SensorThings observation page"),
    ],
    ids=["missing", "empty", "timezone-naive", "interval", "malformed"],
)
def test_sensorthings_requires_an_instant_with_a_timezone(phenomenon_time, message):
    payload = json.dumps({"value": [{"result": 2.0, "phenomenonTime": phenomenon_time}]}).encode()
    source = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: payload,
    )
    source.open()
    with pytest.raises(SensorThingsSourceError, match=message):
        source.read_batch()


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (1, "must be an Observation JSON object"),
        ({"result": True, "phenomenonTime": "2024-01-01T00:00:00Z"}, "scalar number"),
        ({"result": math.inf, "phenomenonTime": "2024-01-01T00:00:00Z"}, "finite"),
        (
            {"result": 1, "phenomenonTime": "2024-01-01T00:00:00Z", "parameters": []},
            "parameters must be an object",
        ),
        (
            {"result": 1, "phenomenonTime": "2024-01-01T00:00:00Z", "parameters": {"ok": 1}},
            "must be boolean",
        ),
    ],
)
def test_sensorthings_rejects_invalid_observation_fields(item, message):
    payload = json.dumps({"value": [item]}).encode()
    source = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        quality_parameter="ok",
        fetcher=lambda request, timeout, limit: payload,
    )
    source.open()
    with pytest.raises(SensorThingsSourceError, match=message):
        source.read_batch()


@pytest.mark.parametrize("error", [TimeoutError("slow"), OSError("offline")])
def test_sensorthings_wraps_transport_errors_and_rejects_non_bytes(error):
    failed = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: (_ for _ in ()).throw(error),
    )
    failed.open()
    with pytest.raises(SensorThingsSourceError, match="request failed") as caught:
        failed.read_batch()
    assert caught.value.__cause__ is error

    wrong_type = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: bytearray(b"{}"),
    )
    wrong_type.open()
    with pytest.raises(SensorThingsSourceError, match="must return response bytes"):
        wrong_type.read_batch()


def test_sensorthings_enforces_response_size_and_reports_http_status(monkeypatch):
    oversized = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        max_response_bytes=2,
        fetcher=lambda request, timeout, limit: b"long",
    )
    oversized.open()
    with pytest.raises(SensorThingsSourceError, match="exceeded 2 bytes"):
        oversized.read_batch()

    class Response:
        status = 503

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Opener:
        def open(self, request, timeout):
            return Response()

    monkeypatch.setattr("timoshenko.sensorthings.build_opener", lambda *handlers: Opener())
    unavailable = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations", sensor_id="s", unit="g"
    )
    unavailable.open()
    with pytest.raises(SensorThingsSourceError, match="server returned HTTP 503"):
        unavailable.read_batch()


def test_sensorthings_requires_open_state_and_close_resets_pagination():
    source = tm.SensorThingsObservationSource(
        "https://sta.example.org/Observations",
        sensor_id="s",
        unit="g",
        fetcher=lambda request, timeout, limit: json.dumps({"value": []}).encode(),
    )
    with pytest.raises(RuntimeError, match=r"open\(\) must be called"):
        source.read_batch()
    source.open()
    with pytest.raises(RuntimeError, match="already open"):
        source.open()
    assert source.read_batch().count == 0
    assert source.read_batch() is None
    source.close()
    with pytest.raises(RuntimeError, match=r"open\(\) must be called"):
        source.read_batch()
    source.open()
    assert source.read_batch().count == 0
    source.close()


def test_plugin_rejects_invalid_factory_without_publishing_contributions():
    class InvalidFactory(GoodPlugin):
        name = "invalid_factory"

        def register(self, registry):
            registry.register_source("staged", lambda: ListSource([]))
            registry.register_source("broken", None)

    registry = tm.PluginRegistry()
    registry.register(GoodPlugin())
    with pytest.raises(tm.PluginLoadError, match="source factory must be callable"):
        registry.register(InvalidFactory())
    assert registry.installed_plugins == ("demo",)
    assert registry.source_names == ("list",)


def test_plugin_rejects_duplicate_names_after_normalization():
    class DuplicateSource(GoodPlugin):
        name = "duplicate_source"

        def register(self, registry):
            registry.register_source("sensor", lambda: ListSource([]))
            registry.register_source(" SENSOR ", lambda: ListSource([]))

    registry = tm.PluginRegistry()
    with pytest.raises(tm.PluginLoadError, match="registered more than once"):
        registry.register(DuplicateSource())
    assert registry.source_names == ()
    assert registry.installed_plugins == ()


def test_source_factory_must_return_an_observation_source():
    class InvalidSource(GoodPlugin):
        name = "invalid_source"

        def register(self, registry):
            registry.register_source("broken", lambda: object())

    registry = tm.PluginRegistry()
    registry.register(InvalidSource())
    with pytest.raises(tm.PluginError, match="did not return an ObservationSource"):
        registry.create_source("broken")


def test_failed_entry_point_identifies_the_plugin(monkeypatch):
    from timoshenko import plugins

    class BrokenEntryPoint:
        name = "broken_plugin"

        def load(self):
            raise RuntimeError("import failed")

    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [BrokenEntryPoint()])
    with pytest.raises(tm.PluginLoadError, match="broken_plugin.*import failed"):
        tm.PluginRegistry.load_entry_points()
