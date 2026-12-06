import secrets

from .errors import ApiError
from .topics import THEMES
from .util import canonical_url


class MatchingStrategy:
    """Replace this strategy to add rules without changing HTTP contracts or providers."""

    def choose(self, cards, tags, seen, *, ranked=False):
        eligible = [
            card
            for card in cards
            if (
                (card["source"], card["content_id"]) not in seen
                and (
                    not card.get("zhihu_content")
                    or ("url", canonical_url(card["zhihu_content"]["url"])) not in seen
                )
            )
        ]
        if not eligible:
            return None
        if tags:
            scores = [len(set(card.get("tags", [])) & set(tags)) for card in eligible]
            best = max(scores)
            eligible = [card for card, score in zip(eligible, scores, strict=True) if score == best]
        return eligible[0] if ranked else secrets.choice(eligible)


class Matcher:
    def __init__(self, repo, zhihu, strategy=None):
        self.repo, self.zhihu = repo, zhihu
        self.strategy = strategy or MatchingStrategy()

    async def match(self, context, *, public_question="", search_only=False):
        if public_question:
            query = await self.zhihu.keywords(public_question)
            if not query:
                return None
            # Prefer the search engine's order and keep unrelated hot cards out of this mode.
            return self.strategy.choose(
                await self.zhihu.search_query(query), [], await self.repo.seen(), ranked=True
            )

        safe = dict(context, tags=[tag for tag in context["tags"] if tag in THEMES])
        if search_only:
            # A current topic is an explicit constraint, never permission to show unrelated hot cards.
            if not safe["tags"]:
                return None
            return self.strategy.choose(
                await self.zhihu.search(safe["tags"]), [], await self.repo.seen(), ranked=True
            )
        if not safe["tags"]:
            return self.strategy.choose(await self.zhihu.hot(), [], await self.repo.seen())
        refined = await self.zhihu.intent(safe)
        seen = await self.repo.seen()
        # Single-user mode always retrieves public knowledge, including emotional themes.
        tags = [tag for tag in refined["tags"] if tag in safe["tags"]] or safe["tags"]
        if tags:
            try:
                chosen = self.strategy.choose(await self.zhihu.search(tags), [], seen)
                if chosen:
                    return chosen
            except ApiError:
                # Search errors can fall back to official hot content within the outer time budget.
                pass
        return self.strategy.choose(await self.zhihu.hot(), [], seen)
