"""Check AppService HTTP shapes, converters and publishers over the SDK, and uncertain outcomes."""

from __future__ import annotations

import json
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer

from components import EmpaiaGatewayError, EmpaiaInput, EmpaiaOutput, PrimitiveType
from components.providers.empaia.converters.rectangle import Rectangle
from components.providers.empaia.converters.wsi import Wsi
from components.providers.empaia.publishers.continuous_pixelmap import (
    ContinuousPixelmap,
)
from components.providers.empaia.publishers.primitive import primitive_body
from components.value_types import regions
from components.value_types.scores import FORMAT, ScoreGrid
from components.value_types.scores import write as write_score_grid
from model_service.providers.empaia.app_service.gateway import JobMode
from model_service.providers.empaia.app_service.http import HttpEmpaiaGateway
from tests.support.empaia_fixtures import PIXELMAP_ID, created, slide_data


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


RECTANGLE = Rectangle(Rectangle.Options())


def replying(make: Callable[[], web.Response]) -> Handler:
    """A handler that answers every request with a fresh `make()`."""

    async def handle(_request: web.Request) -> web.Response:
        return make()

    return handle


class HttpEmpaiaGatewayTests(unittest.IsolatedAsyncioTestCase):
    """Exercise AppService HTTP shapes, input materialization, and uncertain publication outcomes."""

    async def appservice(self, handle: Handler) -> str:
        """Serve `handle` on every route over loopback and return the server's URL.

        An exception in `handle`, such as a failed assertion, fails the test.
        """
        errors: list[Exception] = []

        async def route(request: web.Request) -> web.StreamResponse:
            try:
                return await handle(request)
            except Exception as error:
                errors.append(error)
                return web.Response(status=500)

        self.addCleanup(self.assertEqual, errors, [])
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", route)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        return str(server.make_url("/"))

    async def test_invalid_rectangle_geometry_is_a_safe_integration_error(self) -> None:
        """Verify invalid rectangle geometry is a safe integration error."""
        for coordinate in [float("nan"), float("inf"), True, "10"]:
            with self.subTest(coordinate=coordinate), TemporaryDirectory() as directory:

                async def handle(
                    request: web.Request, coordinate: object = coordinate
                ) -> web.Response:
                    """Return scenario-specific mock HTTP responses and record or assert requests for this gateway test."""
                    if request.path.endswith("/direct-access"):
                        return web.Response(status=404)
                    if request.path.endswith("/inputs/slide"):
                        return web.json_response(slide_data(1200, 600))
                    return web.Response(
                        text=json.dumps(
                            {
                                "upper_left": [coordinate, 20],
                                "width": 100,
                                "height": 50,
                            }
                        ),
                    )

                gateway = HttpEmpaiaGateway(
                    await self.appservice(handle),
                    "job-1",
                    "credential",
                )
                try:
                    with self.assertRaises(EmpaiaGatewayError) as raised:
                        await RECTANGLE.materialize(
                            gateway, EmpaiaInput("roi", "slide"), Path(directory)
                        )
                    self.assertFalse(raised.exception.retryable)
                    self.assertEqual(list(Path(directory).iterdir()), [])
                finally:
                    await gateway.close()

    async def slide_error(
        self, handle: Handler, slide_root: Path | None = None
    ) -> EmpaiaGatewayError:
        """Materialize a slide against the App Service and return the failure."""
        gateway = HttpEmpaiaGateway(
            await self.appservice(handle),
            "job-1",
            "credential",
            slide_root=slide_root,
        )
        try:
            with (
                TemporaryDirectory() as directory,
                self.assertRaises(EmpaiaGatewayError) as raised,
            ):
                await Wsi(Wsi.Options()).materialize(
                    gateway, EmpaiaInput("slide", "slide"), Path(directory)
                )
        finally:
            await gateway.close()
        return raised.exception

    async def test_a_failed_slide_lookup_is_retryable(self) -> None:
        """Verify an outage of the slide lookup does not fail the job for good."""

        async def dropped(request: web.Request) -> web.Response:
            """Drop the connection."""
            assert request.transport is not None
            request.transport.close()
            return web.Response()

        for handle in (replying(lambda: web.Response(status=503)), dropped):
            with self.subTest(handle=handle.__name__):
                error = await self.slide_error(handle)

                self.assertTrue(error.retryable)

    async def test_a_slide_without_a_path_is_refused(self) -> None:
        """Verify a 404, a rejection and a malformed answer of the lookup are final."""
        answers = [
            lambda: web.Response(status=404),
            lambda: web.Response(status=400),
            lambda: web.json_response({"storage_path": None}),
            lambda: web.json_response({"physical_path": 7}),
            lambda: web.json_response(["slide.tiff"]),
        ]
        for index, answer in enumerate(answers):
            with self.subTest(answer=index):
                error = await self.slide_error(replying(answer))

                self.assertFalse(error.retryable)

    async def test_a_slide_off_the_slide_volume_is_refused(self) -> None:
        """A path elsewhere, a link leading out, or a linked MIRAX data directory."""
        with TemporaryDirectory() as directory:
            volume = Path(directory) / "volume"
            elsewhere = Path(directory) / "elsewhere"
            (elsewhere / "slide").mkdir(parents=True)
            (elsewhere / "slide.svs").write_bytes(b"not this job's")
            volume.mkdir()
            (volume / "link.svs").symlink_to(elsewhere / "slide.svs")
            (volume / "slide.mrxs").write_bytes(b"index")
            (volume / "slide").symlink_to(elsewhere / "slide")
            for path in (
                elsewhere / "slide.svs",
                volume / "link.svs",
                volume / "slide.mrxs",
            ):
                with self.subTest(path=path.name):
                    answer = {
                        "physical_path": str(path),
                        "direct_access_supported": True,
                    }
                    error = await self.slide_error(
                        replying(partial(web.json_response, answer)),
                        slide_root=volume,
                    )

                    self.assertFalse(error.retryable)

    async def test_configuration_rejects_nested_nonfinite_values(self) -> None:
        """Verify configuration rejects nested nonfinite values."""
        gateway = HttpEmpaiaGateway(
            await self.appservice(
                replying(
                    lambda: web.Response(
                        text='{"global": {"nested": [NaN]}, "customer": {}}'
                    )
                )
            ),
            "job-1",
            "credential",
        )
        try:
            with self.assertRaises(EmpaiaGatewayError):
                await gateway.get_configuration()
        finally:
            await gateway.close()

    async def test_mode_reply_needs_a_known_mode(self) -> None:
        """Verify a mode reply without a known mode is a nonretryable gateway error."""
        replies = iter([{"mode": "PREPROCESSING"}, {}, {"mode": "UNKNOWN"}])
        gateway = HttpEmpaiaGateway(
            await self.appservice(replying(lambda: web.json_response(next(replies)))),
            "job-1",
            "credential",
        )
        try:
            self.assertEqual(await gateway.get_mode(), JobMode.PREPROCESSING)
            for _ in range(2):
                with self.assertRaises(EmpaiaGatewayError) as raised:
                    await gateway.get_mode()
                self.assertFalse(raised.exception.retryable)
        finally:
            await gateway.close()

    async def test_mutation_guard_runs_first_and_a_refusal_sends_nothing(self) -> None:
        """Verify the mutation guard runs before the request and a refusing one sends none."""
        events: list[str] = []
        refusal: Exception | None = None

        async def guard() -> None:
            """Record that mutation guarding ran, refusing once `refusal` is set."""
            events.append("guard")
            if refusal is not None:
                raise refusal

        async def handle(request: web.Request) -> web.Response:
            """Return scenario-specific mock HTTP responses and record or assert requests for this gateway test."""
            self.assertEqual(request.headers["Authorization"], "Bearer credential")
            events.append("request")
            return web.Response(status=503)

        gateway = HttpEmpaiaGateway(
            await self.appservice(handle),
            "job-1",
            "credential",
        )
        gateway.set_before_mutation(guard)
        try:
            with self.assertRaises(EmpaiaGatewayError) as raised:
                await gateway.finalize()
            self.assertEqual(events, ["guard", "request"])
            self.assertTrue(raised.exception.retryable)
            self.assertTrue(raised.exception.outcome_unknown)
            refusal = RuntimeError("claim lost")
            with self.assertRaises(RuntimeError) as refused:
                await gateway.finalize()
            self.assertIs(refused.exception, refusal)
            self.assertEqual(events, ["guard", "request", "guard"])
        finally:
            await gateway.close()

    async def test_configuration_is_flattened_and_direct_input_is_linked(self) -> None:
        """Verify configuration is flattened and direct input is linked."""
        with TemporaryDirectory() as directory:
            source = Path(directory) / "slide.tiff"
            source.write_bytes(b"slide")

            async def handle(request: web.Request) -> web.Response:
                """Return scenario-specific mock HTTP responses and record or assert requests for this gateway test."""
                if request.path.endswith("/configuration"):
                    return web.json_response(
                        {"global": {"stride": 0.5}, "customer": {"tiles": 8}}
                    )
                if request.path.endswith("/direct-access"):
                    return web.json_response(
                        # As CDS answers: absolute under its data directory,
                        # and relative to it.
                        {
                            "slide_id": "slide-1",
                            "physical_path": str(source),
                            "storage_path": "slide.tiff",
                            "direct_access_supported": True,
                        },
                    )
                raise AssertionError(request.path)

            gateway = HttpEmpaiaGateway(
                await self.appservice(handle),
                "job-1",
                "credential",
                slide_root=Path(directory),
            )
            workspace = Path(directory) / "workspace"
            workspace.mkdir()

            configuration = await gateway.get_configuration()
            destination = await Wsi(Wsi.Options()).materialize(
                gateway, EmpaiaInput("slide", "slide"), workspace
            )

            self.assertEqual(configuration, {"stride": 0.5, "tiles": 8})
            self.assertEqual(destination, workspace / source.name)
            self.assertTrue(destination.is_symlink())
            self.assertEqual(destination.read_bytes(), b"slide")
            await gateway.close()

    async def test_inline_outputs_and_lifecycle_use_appservice_contract(self) -> None:
        """Verify inline outputs and lifecycle use AppService contract."""
        requests: list[tuple[str, str, object | None]] = []

        async def handle(request: web.Request) -> web.Response:
            """Return scenario-specific mock HTTP responses and record or assert requests for this gateway test."""
            content = await request.read()
            body = json.loads(content) if content else None
            requests.append((request.method, request.path, body))
            if request.method == "POST":
                assert body is not None
                return web.json_response({**body, "id": PIXELMAP_ID})
            return web.json_response({})

        gateway = HttpEmpaiaGateway(
            await self.appservice(handle),
            "job-1",
            "credential",
        )

        await gateway.post_output(
            "score", primitive_body("score", "job-1", PrimitiveType.FLOAT, 0.75)
        )
        await gateway.finalize()
        await gateway.report_failure("failed safely")
        await gateway.close()

        method, path, body = requests[0]
        assert isinstance(body, dict)
        self.assertEqual((method, path), ("POST", "/v3/job-1/outputs/score"))
        # The SDK sends the whole typed model; these are the fields that matter.
        self.assertEqual(
            {
                key: body[key]
                for key in ("name", "type", "value", "creator_id", "creator_type")
            },
            {
                "name": "score",
                "type": "float",
                "value": 0.75,
                "creator_id": "job-1",
                "creator_type": "job",
            },
        )
        self.assertEqual(
            requests[1:],
            [
                ("PUT", "/v3/job-1/finalize", None),
                ("PUT", "/v3/job-1/failure", {"user_message": "failed safely"}),
            ],
        )

    async def test_input_presence_comes_from_appservice_404(self) -> None:
        """Verify a 404 means the job lacks the input, while other failures stay errors."""

        async def handle(request: web.Request) -> web.Response:
            if request.path.endswith("/inputs/slide"):
                return web.json_response({"id": "slide-1"})
            if request.path.endswith("/inputs/region_of_interest"):
                return web.json_response({"detail": "No such input"}, status=404)
            return web.Response(status=503)

        gateway = HttpEmpaiaGateway(
            await self.appservice(handle),
            "job-1",
            "credential",
        )
        try:
            self.assertTrue(await gateway.has_input("slide"))
            self.assertFalse(await gateway.has_input("region_of_interest"))
            with self.assertRaises(EmpaiaGatewayError) as raised:
                await gateway.has_input("other")
            self.assertTrue(raised.exception.retryable)
        finally:
            await gateway.close()

    async def test_a_rectangle_becomes_a_region(self) -> None:
        """A rectangle is a region in level-0 pixels."""

        async def handle(request: web.Request) -> web.Response:
            """Return scenario-specific mock HTTP responses and record or assert requests for this gateway test."""
            if request.path.endswith("/direct-access"):
                return web.Response(status=404)
            if request.path.endswith("/inputs/slide"):
                return web.json_response(slide_data(1200, 600))
            if request.path.endswith("/inputs/region_of_interest"):
                return web.json_response(
                    {"upper_left": [10.2, 20.8], "width": 100, "height": 50}
                )
            raise AssertionError(request.path)

        with TemporaryDirectory() as directory:
            gateway = HttpEmpaiaGateway(
                await self.appservice(handle),
                "job-1",
                "credential",
            )

            destination = await RECTANGLE.materialize(
                gateway, EmpaiaInput("region_of_interest", "slide"), Path(directory)
            )

            (region,) = regions.read(destination)
            self.assertEqual(destination, Path(directory) / "regions.geojson")
            # Without an annotation ID, the region is named after the input.
            self.assertEqual(region.id, "region_of_interest")
            self.assertEqual(region.geometry.bounds, (10.2, 20.8, 110.2, 70.8))
            await gateway.close()

    async def test_the_score_grid_publisher_uploads_through_the_sdk(
        self,
    ) -> None:
        uploaded: list[str] = []

        async def handle(request: web.Request) -> web.Response:
            if request.path.endswith("/inputs/slide"):
                return web.json_response(slide_data())
            if request.method == "POST":
                body = await request.json()
                self.assertEqual(
                    [level["slide_level"] for level in body["levels"]], [4, 5]
                )
                return web.json_response(created(body))
            if request.method == "PUT" and "/pixelmaps/" in request.path:
                uploaded.append(request.path)
                return web.Response(status=204)
            raise AssertionError((request.method, request.path))

        values = np.full((1, 4, 6), np.nan, dtype=np.float32)
        values[0, 1, 2] = 0.75
        with TemporaryDirectory() as directory:
            path = Path(directory) / "heatmap.npz"
            write_score_grid(
                path,
                ScoreGrid(values, 0, (384, 256), 64.0, (0.25, 0.25)),
            )
            gateway = HttpEmpaiaGateway(
                await self.appservice(handle),
                "job-1",
                "credential",
            )
            commit = await ContinuousPixelmap.from_options(
                {"type": "continuous_pixelmap"}
            ).prepare(
                gateway, EmpaiaOutput("heatmap", "slide"), path, FORMAT.media_type
            )
            await commit()
            await gateway.close()

        # One tile on each of levels 4 and 5.
        self.assertEqual(len(uploaded), 2)

    async def test_configuration_rejects_ambiguous_sections(self) -> None:
        """Verify configuration rejects ambiguous sections."""
        gateway = HttpEmpaiaGateway(
            await self.appservice(
                replying(
                    lambda: web.json_response(
                        {"global": {"tiles": 8}, "customer": {"tiles": 16}}
                    )
                )
            ),
            "job-1",
            "credential",
        )

        with self.assertRaises(EmpaiaGatewayError) as raised:
            await gateway.get_configuration()

        self.assertFalse(raised.exception.retryable)
        await gateway.close()
