"""Encode a browser preview from a Mosaico camera topic, retaining sample timestamps."""
from fractions import Fraction
from io import BytesIO
import json
import sys


def encode(request):
    import av
    from PIL import Image
    from mosaicolabs import MosaicoClient, CompressedImage

    output = BytesIO()
    with MosaicoClient.connect(request["host"], request["port"]) as client:
        sequence = client.sequence_handler(request["name"])
        if sequence is None:
            raise ValueError("Recording unavailable")
        try:
            topic = request["topic"]
            if topic not in sequence.topics or not topic.startswith("/observation/images/"):
                raise ValueError("Camera unavailable")
            metadata = sequence.user_metadata
            native = metadata.get("libero", {})
            fps = native.get("fps") or metadata.get("_lerobot_", {}).get("info", {}).get("fps", 20)
            origin = sequence.timestamp_ns_min
            with av.open(output, "w", format="mp4") as movie:
                stream = movie.add_stream("libx264", rate=Fraction(str(fps)))
                clock = Fraction(1, 90000)
                stream.codec_context.time_base = clock
                stream.options = {"preset": "veryfast", "crf": "17", "g": "10"}
                count = 0
                for msg in sequence.get_topic_handler(topic).get_data_streamer():
                    data = msg.get_data(CompressedImage)
                    with Image.open(BytesIO(data.data)) as source:
                        image = source.convert("RGB")
                    if native.get("image_convention") == "opengl":
                        image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                    if count == 0:
                        stream.width, stream.height = image.size
                        stream.pix_fmt = "yuv420p" if all(n % 2 == 0 for n in image.size) else "yuv444p"
                    frame = av.VideoFrame.from_image(image)
                    frame.time_base = clock
                    frame.pts = round((msg.timestamp_ns - origin) * 90000 / 1_000_000_000)
                    for packet in stream.encode(frame):
                        movie.mux(packet)
                    count += 1
                if not count:
                    raise ValueError("Empty camera stream")
                for packet in stream.encode():
                    movie.mux(packet)
        finally:
            sequence.close()
    return output.getvalue()


if __name__ == "__main__":
    sys.stdout.buffer.write(encode(json.load(sys.stdin)))
