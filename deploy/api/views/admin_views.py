from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.db.models import Count, Max, Q

from api.models import User, Lead, Customer, DomainType, Team, AuditLog
from api.permissions import IsAdminUser
from api.helpers import (
    LEAD_SUMMARY_SELECT_RELATED,
    get_lead_detail_queryset,
    paginate_queryset,
    present_lead,
    present_lead_summary,
    safe_user,
)


class AdminOverviewView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        total_users = User.objects.filter(role__in=['admin', 'lead_user'], is_active=True).count()
        total_customers = Customer.objects.count()
        total_domains = DomainType.objects.filter(is_active=True).count()
        total_teams = Team.objects.filter(is_active=True).count()

        statuses = [
            'new', 'contacted', 'replied', 'interested',
            'meeting_scheduled', 'proposal_sent', 'negotiation', 'won', 'lost'
        ]
        status_rows = list(
            Lead.objects.values('status').annotate(
                c=Count('id'),
                unassigned=Count('id', filter=Q(assigned_to__isnull=True)),
            )
        )
        total_leads = sum(r['c'] for r in status_rows)
        unassigned_leads = sum(r['unassigned'] for r in status_rows)
        status_map = {item['status']: item['c'] for item in status_rows}
        status_breakdown = {s: status_map.get(s, 0) for s in statuses}

        won_count = status_breakdown.get('won', 0)
        conversion_rate = round((won_count / total_leads * 100), 1) if total_leads > 0 else 0

        return Response({
            'success': True,
            'overview': {
                'totalUsers': total_users,
                'totalLeads': total_leads,
                'unassignedLeads': unassigned_leads,
                'totalCustomers': total_customers,
                'totalDomains': total_domains,
                'totalTeams': total_teams,
                'statusBreakdown': status_breakdown,
                'conversionRate': conversion_rate,
            }
        })


class AdminCompaniesView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        search = request.query_params.get('search', '').strip()
        qs = User.objects.filter(role__in=['admin', 'lead_user'])
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(email__icontains=search))

        qs = qs.order_by('-created_at')
        users, pagination = paginate_queryset(qs, request, default_page_size=50, max_page_size=100)
        company_ids = [u.id for u in users]

        assigned_map = {}
        uploaded_map = {}
        customers_map = {}

        if company_ids:
            for row in (
                Lead.objects.filter(assigned_to_id__in=company_ids)
                .values('assigned_to_id')
                .annotate(
                    total=Count('id'),
                    won=Count('id', filter=Q(status='won')),
                    lost=Count('id', filter=Q(status='lost')),
                    last_activity=Max('updated_at'),
                )
            ):
                assigned_map[row['assigned_to_id']] = row

            for row in (
                Lead.objects.filter(created_by_id__in=company_ids)
                .values('created_by_id')
                .annotate(c=Count('id'))
            ):
                uploaded_map[row['created_by_id']] = row['c']

            for row in (
                Customer.objects.filter(owner_id__in=company_ids)
                .values('owner_id')
                .annotate(c=Count('id'))
            ):
                customers_map[row['owner_id']] = row['c']

        results = []
        for u in users:
            a = assigned_map.get(u.id, {})
            last_activity = a.get('last_activity')
            results.append({
                'id': u.id,
                '_id': u.id,
                'name': u.name,
                'email': u.email,
                'role': u.role,
                'companyName': u.name,
                'isActive': bool(u.is_active),
                'createdAt': u.created_at.isoformat() if u.created_at else None,
                'totalLeads': a.get('total', 0),
                'uploadedLeads': uploaded_map.get(u.id, 0),
                'customers': customers_map.get(u.id, 0),
                'wonLeads': a.get('won', 0),
                'lostLeads': a.get('lost', 0),
                'lastActivityAt': last_activity.isoformat() if last_activity else None,
            })

        return Response({
            'success': True,
            'count': pagination['total'],
            'total': pagination['total'],
            'page': pagination['page'],
            'pageSize': pagination['pageSize'],
            'totalPages': pagination['totalPages'],
            'hasNext': pagination['hasNext'],
            'hasPrev': pagination['hasPrev'],
            'pagination': pagination,
            'companies': results
        })


class AdminCompanyDetailView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, id):
        u = User.objects.filter(id=id, role__in=['admin', 'lead_user']).first()
        if not u:
            return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        assigned_agg = Lead.objects.filter(assigned_to_id=id).aggregate(
            total=Count('id'),
            won=Count('id', filter=Q(status='won')),
            lost=Count('id', filter=Q(status='lost')),
        )
        uploaded = Lead.objects.filter(created_by_id=id).count()

        return Response({
            'success': True,
            'company': {
                'id': u.id,
                '_id': u.id,
                'name': u.name,
                'email': u.email,
                'role': u.role,
                'companyName': u.name,
                'isActive': bool(u.is_active),
                'createdAt': u.created_at.isoformat() if u.created_at else None,
            },
            'stats': {
                'total': assigned_agg['total'] or 0,
                'uploaded': uploaded,
                'won': assigned_agg['won'] or 0,
                'lost': assigned_agg['lost'] or 0,
            }
        })


class AdminCompanyLeadsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, id):
        u = User.objects.filter(id=id, role__in=['admin', 'lead_user']).first()
        if not u:
            return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        qs = Lead.objects.filter(assigned_to_id=id)

        stat = request.query_params.get('status')
        if stat == 'active':
            qs = qs.exclude(status__in=['won', 'lost'])
        elif stat and stat != 'all':
            qs = qs.filter(status=stat)

        search = request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(email__icontains=search) |
                Q(company__icontains=search) |
                Q(phone__icontains=search) |
                Q(city__icontains=search) |
                Q(state__icontains=search)
            )

        order_by = 'created_at' if request.query_params.get('sort') == 'oldest' else '-created_at'
        qs = qs.select_related(*LEAD_SUMMARY_SELECT_RELATED).order_by(order_by)
        leads_rows, pagination = paginate_queryset(qs, request, default_page_size=25, max_page_size=100)
        leads_list = [present_lead_summary(lead) for lead in leads_rows]

        return Response({
            'success': True,
            'count': len(leads_list),
            'total': pagination['total'],
            'page': pagination['page'],
            'pageSize': pagination['pageSize'],
            'totalPages': pagination['totalPages'],
            'hasNext': pagination['hasNext'],
            'hasPrev': pagination['hasPrev'],
            'pagination': pagination,
            'leads': leads_list
        })


class AdminCompanyLeadDetailView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, id, lid):
        lead = get_lead_detail_queryset().filter(
            id=lid
        ).filter(
            Q(assigned_to_id=id) | Q(created_by_id=id)
        ).first()

        if not lead:
            return Response({'success': False, 'message': 'Lead not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'success': True,
            'lead': present_lead(lead)
        })


class AdminAllLeadsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        qs = Lead.objects.all()

        search = request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(email__icontains=search) |
                Q(company__icontains=search) |
                Q(phone__icontains=search) |
                Q(address__icontains=search) |
                Q(primary_domain__icontains=search) |
                Q(final_domain__icontains=search) |
                Q(city__icontains=search) |
                Q(state__icontains=search)
            )

        stat = request.query_params.get('status')
        if stat == 'active':
            qs = qs.exclude(status__in=['won', 'lost'])
        elif stat and stat != 'all':
            qs = qs.filter(status=stat)

        domain_type_id = request.query_params.get('domainTypeId')
        if domain_type_id:
            qs = qs.filter(domain_type_id=domain_type_id)

        source = request.query_params.get('source')
        if source and source != 'all':
            qs = qs.filter(source=source)

        company_id = request.query_params.get('companyId')
        if company_id and company_id != 'all':
            qs = qs.filter(assigned_to_id=company_id)

        assigned = request.query_params.get('assigned')
        if assigned == 'no':
            qs = qs.filter(assigned_to__isnull=True)
        elif assigned == 'yes':
            qs = qs.filter(assigned_to__isnull=False)

        stats_agg = qs.aggregate(
            total=Count('id'),
            won=Count('id', filter=Q(status='won')),
            lost=Count('id', filter=Q(status='lost')),
            companies_count=Count('assigned_to_id', distinct=True),
        )

        order_by = 'created_at' if request.query_params.get('sort') == 'oldest' else '-created_at'
        ordered_qs = qs.select_related(*LEAD_SUMMARY_SELECT_RELATED).order_by(order_by)
        leads_rows, pagination = paginate_queryset(
            ordered_qs, request, default_page_size=25, max_page_size=100, total=stats_agg['total']
        )
        leads_list = [present_lead_summary(lead) for lead in leads_rows]

        return Response({
            'success': True,
            'count': len(leads_list),
            'total': pagination['total'],
            'page': pagination['page'],
            'pageSize': pagination['pageSize'],
            'totalPages': pagination['totalPages'],
            'hasNext': pagination['hasNext'],
            'hasPrev': pagination['hasPrev'],
            'pagination': pagination,
            'stats': {
                'total': stats_agg['total'] or 0,
                'won': stats_agg['won'] or 0,
                'lost': stats_agg['lost'] or 0,
                'companiesRepresented': stats_agg['companies_count'] or 0,
            },
            'leads': leads_list
        })


class AdminAuditLogsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        qs = AuditLog.objects.all().select_related('actor').order_by('-created_at')

        entity_type = request.query_params.get('entityType')
        if entity_type:
            qs = qs.filter(entity_type=entity_type)

        actor_id = request.query_params.get('actorId')
        if actor_id:
            qs = qs.filter(actor_id=actor_id)

        action = request.query_params.get('action')
        if action:
            qs = qs.filter(action__icontains=action)

        logs, pagination = paginate_queryset(qs, request, default_page_size=50, max_page_size=500)

        results = []
        for log in logs:
            results.append({
                'id': str(log.id),
                'actorId': log.actor_id,
                'entityType': log.entity_type,
                'entityId': log.entity_id,
                'action': log.action,
                'oldValue': log.old_value,
                'newValue': log.new_value,
                'metadata': log.metadata,
                'createdAt': log.created_at.isoformat() if log.created_at else None,
                'actor': safe_user(log.actor) if log.actor else None
            })

        return Response({
            'success': True,
            'total': pagination['total'],
            'page': pagination['page'],
            'pageSize': pagination['pageSize'],
            'totalPages': pagination['totalPages'],
            'hasNext': pagination['hasNext'],
            'hasPrev': pagination['hasPrev'],
            'pagination': pagination,
            'logs': results
        })
