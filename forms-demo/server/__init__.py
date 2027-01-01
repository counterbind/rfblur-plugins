"""Forms demo (interface 3, "Messages and links"): two kinds of message that rfblur draws itself from their payload, and a window each to write them in.

  forms-demo.checkin   {who, where, how}              a check-in form
  forms-demo.poll      {question, answers, choices}   a question; its buttons run the action "vote" with the poll message's number
  forms-demo.card      {title, note}                  drawn by this plugin's own locked frame (the "card" pane), one frame for each message on the screen

The plugin's page (page/index.html) is only the window a message is written in; it hands {text, kind, payload} back with `compose`, and the message goes
out the usual way. Nothing here sends, reaches an outside host or keeps anything beyond the vote counts while rfblur runs.
"""


def setup(ctx):
    ctx.message_kind("checkin", "Check-in", "A check-in: who is reporting, where they are and how they are.")
    ctx.message_kind("poll", "Poll", "A question with two answers that people vote for with a button.")
    ctx.message_kind("card", "Card", "A small card the plugin draws itself, in a locked frame.")
    votes = {}                                  # poll message number -> {answer: count}; kept in memory only (this is a demonstration)

    def vote(message, choice="yes"):
        counts = votes.setdefault(int(message), {})
        choice = str(choice or "yes")[:20]
        counts[choice] = counts.get(choice, 0) + 1
        return {"counts": dict(counts)}
    ctx.action("vote", vote)
