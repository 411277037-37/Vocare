from experiments.persona_adaptation.diagnose_chat_round18 import language_metrics, retrieval, strategies
from experiments.persona_adaptation.interaction_profile import InteractionProfile, Turn

PAIR=(1,2)


def turn(i, action="acknowledge", labels=("share",)):
    return Turn(PAIR,(str(i-1),str(i)),i,"今天看到一朵花。","收到。","",
                frozenset(labels),(action,))


def profile(*turns):
    return InteractionProfile(turns,PAIR,authorized=True,minimum=2)


def test_full_history_rescues_window_with_no_examples_but_not_unlabelled_turn():
    retrieved=retrieval(profile(),profile(turn(4),turn(6)),
                        [turn(8),turn(10,labels=())],6)
    assert retrieved["reasons"]=={"without_labels":1,"label_without_full_history":0,"lost_in_recent_window":1}
    assert retrieved["arms"]["recent"]["coverage"]==0
    assert retrieved["arms"]["full"]["coverage"]==retrieved["arms"]["mixed"]["coverage"]==.5
    assert retrieved["arms"]["mixed"]["older_examples"]==2
    assert retrieved["arms"]["mixed"]["outside_training"]==0


def test_strategy_labels_confusion_and_rare_denominator_are_explicit():
    old=profile(turn(3),turn(5),turn(7,"humor"))
    result=strategies(old,old,[turn(9),turn(11,"humor")])
    for arm in ("S2_recent","most_common"):
        metrics=result["arms"][arm]
        assert metrics["top1_rate"]==.5
        assert metrics["confusion_primary"]["humor"]=={"acknowledge":1}
        assert metrics["per_strategy"]["humor"]["f1"]==0
    assert result["arms"]["S2_full"]["rare_top3"]==2


def test_language_missing_candidates_are_counted_as_unmatched():
    result=language_metrics({"terms":set(),"length_chars":4},{"terms":{"測試"},"length_chars":7})
    assert result["terms"]==0 and result["length_chars"]==3
    assert result["phrases"] is None
