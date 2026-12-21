import unittest

from pipecat.utils.text.base_text_aggregator import AggregationType

from hb_voice.tts import FirstClauseAggregator, ResilientElevenLabsTTSService


async def chunks(aggregator, text, size=3):
    out = []
    for i in range(0, len(text), size):
        out += [a.text async for a in aggregator.aggregate(text[i:i + size])]
    rest = await aggregator.flush()
    return out + ([rest.text] if rest else [])


class FirstClauseTest(unittest.IsolatedAsyncioTestCase):
    async def split(self, text, size=3):
        return await chunks(FirstClauseAggregator(aggregation_type=AggregationType.SENTENCE), text, size)

    async def test_only_the_first_clause_is_released_early(self):
        self.assertEqual(
            await self.split("Mình thấy quả bóng, nó màu đỏ, đẹp lắm. Bạn thích, đúng không?"),
            ["Mình thấy quả bóng,", "nó màu đỏ, đẹp lắm.", "Bạn thích, đúng không?"])

    async def test_numbers_and_short_openers_stay_whole(self):
        for text in ("Cây này cao 3,5 mét nhé.", "Không, mình không được đi đâu.", "Dạ có, mình nghe đây."):
            with self.subTest(text):
                self.assertEqual(await self.split(text), [text])

    async def test_no_text_is_lost_for_any_token_size(self):
        text = "Bạn ơi nghe này, giá 1.250 đồng: rẻ lắm! Mình không được chọn hộ, bạn chọn nhé."
        for size in range(1, 12):
            with self.subTest(size=size):
                self.assertEqual(" ".join(await self.split(text, size)), text)

    async def test_sentence_mode_stays_the_default(self):
        def service(**kwargs):
            return ResilientElevenLabsTTSService(
                api_key="offline", settings=ResilientElevenLabsTTSService.Settings(voice="v"), **kwargs)
        self.assertNotIsInstance(service()._text_aggregator, FirstClauseAggregator)
        self.assertIsInstance(service(first_chunk="clause")._text_aggregator, FirstClauseAggregator)


if __name__ == "__main__":
    unittest.main()
