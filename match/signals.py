from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import Match
from voting.models import Voting, Fan
from django.db.models import Count, Sum
from django.db import models, transaction
import logging
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync

# Setup logging
logger = logging.getLogger(__name__)


def recalculate_fan_points():
    print("Recalculating fan points...")
    # Reset all fans
    Fan.objects.update(points=0)

    # Aggregate votes by user
    user_points = Voting.objects.values('user').annotate(total_points=Sum('points_earned'))

    # Update each fan
    for up in user_points:
        if up['user']:
            Fan.objects.update_or_create(
                user_id=up['user'],
                defaults={'points': up['total_points'] or 0}
            )


@receiver(post_save, sender=Match)
def update_voting_points(sender, instance, created, raw, **kwargs):
    if raw or instance.status != 'finished' or not instance.winner:
        return

    try:
        with transaction.atomic():
            # ---- Reset vote points for this match ----
            Voting.objects.filter(match=instance).update(points_earned=0)

            # ---- Fresh calculation for this match ----
            votes = Voting.objects.filter(match=instance).aggregate(
                team_a_votes=Count('pk', filter=models.Q(who_will_win='team_a')),
                team_b_votes=Count('pk', filter=models.Q(who_will_win='team_b')),
                draw_votes=Count('pk', filter=models.Q(who_will_win='draw'))
            )

            vote_counts = {
                'team_a': votes['team_a_votes'],
                'team_b': votes['team_b_votes'],
                'draw': votes['draw_votes']
            }
            majority_team = max(vote_counts, key=vote_counts.get)

            seen_users = set()
            all_votes = Voting.objects.filter(match=instance).select_related('user')

            for vote in all_votes:
                if vote.user_id in seen_users:
                    continue
                seen_users.add(vote.user_id)

                points = 0
                if vote.who_will_win == instance.winner:
                    points += 1
                    if instance.winner != majority_team:
                        points += 1
                    if (vote.goal_difference is not None and 
                        instance.goal_difference is not None and 
                        vote.goal_difference == instance.goal_difference):
                        points += 1

                vote.points_earned = points
                vote.save(update_fields=['points_earned'])

            # ---- After recalculation of this match, rebuild all fan points ----
            recalculate_fan_points()

            # ---- Mark as calculated without re-triggering signal ----
            Match.objects.filter(pk=instance.pk).update(points_calculated=True)

            logger.info(
                f"Points updated for match {instance.id} "
                f"({instance.team_a} vs {instance.team_b}) - "
                f"Winner: {instance.winner}, Majority: {majority_team}, Votes: {vote_counts}"
            )

    except Exception as e:
        logger.error(f"Error updating points for match {instance.id}: {str(e)}")
        raise
