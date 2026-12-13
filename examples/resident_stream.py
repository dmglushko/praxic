"""Sum consecutive integers with a fixed resident working set."""

from array import array

from praxic.resident import ResidentSession
from praxic.resident_stream import ResidentStream


def generate(start, stop):
    return memoryview(array("q", range(start, stop)))


def update(total, block):
    total[0] += sum(block)


def main():
    items = 1_000_003
    width = array("q").itemsize
    stream = ResidentStream(
        device="cpu", items=items, block_items=4096, item_bytes=width,
        accumulator_bytes=width, initialize=lambda: memoryview(array("q", [0])),
        generate=generate, update=update,
    )
    with ResidentSession({"cpu": 4097 * width}) as session:
        print(stream.plan(session))
        result, metrics = stream(session)
        with result:
            total = session.get(result)[0]
            if total != items * (items - 1) // 2:
                raise ArithmeticError("incorrect sum")
            print(total, metrics)


if __name__ == "__main__":
    main()
