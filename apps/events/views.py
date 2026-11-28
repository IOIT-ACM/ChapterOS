from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required, user_passes_test
from .models import Event, EventCategory, EventHistory, AcademicYear, ACADEMIC_YEAR_CHOICES
from .forms import EventForm, BulkUploadForm
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.core.exceptions import PermissionDenied
from datetime import datetime, date, timedelta
from django.db.models import Q, Model
from functools import wraps
import csv
import io
import json
import random
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt


def log_event_history(event, user, action, changes=None):
    if action == 'created':
        EventHistory.objects.create(
            event=event,
            user=user,
            action=action
        )
    elif action == 'updated' and changes:
        for field, values in changes.items():
            EventHistory.objects.create(
                event=event,
                user=user,
                action=action,
                field_changed=field,
                old_value=str(values['old']),
                new_value=str(values['new'])
            )

def is_editor(user):
    if user.is_authenticated:
        return user.groups.filter(name__in=['Admin', 'Core']).exists()
    return False

def is_chair(user):
    if user.is_authenticated:
        return user.groups.filter(name='Chair').exists()
    return False

def api_auth_required(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Authentication required.'}, status=401)
        
        is_visitor_only = request.user.groups.filter(name='Visitor').exists() and request.user.groups.count() == 1
        if is_visitor_only:
            return JsonResponse({'error': 'You do not have permission to access this data.'}, status=403)
        
        return view_func(request, *args, **kwargs)
    return _wrapped_view

@csrf_exempt
@require_POST
def api_filter_events(request):
    month_str = request.GET.get('month')
    year_str = request.GET.get('year')

    try:
        data = json.loads(request.body) if request.body else {}
        categories = data.get('categories', [])
        academic_years = data.get('academic_years', [])
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON in request body.'}, status=400)

    if month_str and year_str:
        try:
            month, year = int(month_str), int(year_str)
            if not (1 <= month <= 12):
                raise ValueError("Month out of range.")
            start_date = date(year, month, 1)
            if month == 12:
                end_date = date(year, 12, 31)
            else:
                end_date = date(year, month + 1, 1) - timedelta(days=1)
        except (ValueError, TypeError):
            return JsonResponse({'error': 'Invalid month or year in query parameters.'}, status=400)
    else:
        try:
            start_date_str = data['start_date']
            end_date_str = data['end_date']
            start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        except KeyError:
            return JsonResponse({'error': 'Missing required fields (start_date, end_date) in body when month/year params are absent.'}, status=400)
        except ValueError:
            return JsonResponse({'error': 'Invalid date format in body. Use YYYY-MM-DD.'}, status=400)

    if academic_years:
        valid_academic_years = set(code for code, _ in ACADEMIC_YEAR_CHOICES)
        invalid_years = [year for year in academic_years if year not in valid_academic_years]
        if invalid_years:
            return JsonResponse({
                'error': f"Invalid academic year codes: {invalid_years}. Valid codes are: {', '.join(valid_academic_years)}."
            }, status=400)

    date_filter = Q(start_date__lte=end_date) & (Q(end_date__gte=start_date) | Q(end_date__isnull=True, start_date__gte=start_date))
    queryset = Event.objects.filter(date_filter).select_related('category').prefetch_related('academic_years')

    if categories and isinstance(categories, list):
        category_q_filter = Q()
        for category_name in set(categories):
            if category_name.lower() == 'acm':
                category_q_filter |= ~Q(category__name__iexact='college')
            elif category_name.lower() == 'non-acm':
                category_q_filter |= Q(category__name__iexact='college')
            else:
                category_q_filter |= Q(category__name__iexact=category_name)
        if category_q_filter:
            queryset = queryset.filter(category_q_filter)

    if academic_years:
        queryset = queryset.filter(academic_years__name__in=academic_years).distinct()

    response_data = []
    for event in queryset:
        response_data.append({
            "id": event.id,
            "title": event.title,
            "description": event.description,
            "start_date": event.start_date.isoformat(),
            "end_date": event.end_date.isoformat() if event.end_date else None,
            "location": event.location,
            "category": event.category.name if event.category else "Uncategorized",
            "color": event.category.color if event.category else "#4A5568",
            "academic_years": [ay.name for ay in event.academic_years.all()],
        })

    return JsonResponse(response_data, safe=False)

@login_required
def calendar_view(request):
    form = EventForm()
    context = {
        'form': form,
        'is_editor': is_editor(request.user),
        'is_chair': is_chair(request.user),
    }
    return render(request, 'events/calendar.html', context)

@user_passes_test(is_editor)
@api_auth_required
def api_bulk_add_categories(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST method required.'}, status=405)

    try:
        data = json.loads(request.body)
        category_names = data.get('categories', [])
        if not isinstance(category_names, list):
            raise ValueError("Invalid data format: 'categories' must be a list.")
    except (json.JSONDecodeError, ValueError) as e:
        return JsonResponse({'error': str(e)}, status=400)

    created_count = 0
    existing_names_lower = set(name.lower() for name in EventCategory.objects.values_list('name', flat=True))

    new_categories_to_create = []
    for name in category_names:
        if name.strip() and name.strip().lower() not in existing_names_lower:
            color = f"#{random.randint(0, 0xFFFFFF):06x}"
            new_categories_to_create.append(EventCategory(name=name.strip(), color=color))
            existing_names_lower.add(name.strip().lower())

    if new_categories_to_create:
        EventCategory.objects.bulk_create(new_categories_to_create)
        created_count = len(new_categories_to_create)

    return JsonResponse({'message': f'Successfully created {created_count} new categories.', 'created_count': created_count})

@api_auth_required
def api_event_categories(request):
    categories = EventCategory.objects.all().values('id', 'name', 'color')
    return JsonResponse(list(categories), safe=False)

@api_auth_required
def api_event_statuses(request):
    statuses = Event.STATUS_CHOICES
    return JsonResponse(statuses, safe=False)

@api_auth_required
def api_events(request):
    view_type = request.GET.get('view', 'month')
    date_str = request.GET.get('date')
    
    try:
        base_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        base_date = date.today()

    if view_type == 'day':
        start_date = base_date
        end_date = base_date
    elif view_type == 'week':
        start_date = base_date - timedelta(days=base_date.isoweekday() % 7)
        end_date = start_date + timedelta(days=6)
    elif view_type == 'year':
        start_date = date(base_date.year, 1, 1)
        end_date = date(base_date.year, 12, 31)
    else:
        start_of_month = base_date.replace(day=1)
        start_date = start_of_month - timedelta(days=start_of_month.isoweekday() % 7)
        end_date = start_date + timedelta(days=41)

    queryset = Event.objects.select_related('category', 'created_by').prefetch_related('academic_years').filter(
        Q(start_date__lte=end_date, end_date__gte=start_date) |
        Q(start_date__range=(start_date, end_date), end_date__isnull=True)
    ).order_by('start_date', 'start_time')

    if not is_editor(request.user):
        queryset = queryset.filter(privacy='PUBLIC', status__in=['PLANNED', 'IN_PROGRESS', 'COMPLETED'])

    events_data = []
    for event in queryset:
        academic_years_data = [{'id': ay.id, 'name': ay.name, 'display': ay.get_name_display()} for ay in event.academic_years.all()]
        
        events_data.append({
            'id': event.id,
            'title': event.title,
            'description': event.description,
            'start_date': event.start_date.isoformat() if event.start_date else None,
            'end_date': event.end_date.isoformat() if event.end_date else None,
            'start_time': event.start_time.strftime('%H:%M') if event.start_time else None,
            'end_time': event.end_time.strftime('%H:%M') if event.end_time else None,
            'location': event.location,
            'status': event.status,
            'get_status_display': event.get_status_display(),
            'privacy': event.privacy,
            'category': event.category.id if event.category else None,
            'category_name': event.category.name if event.category else 'Uncategorized',
            'category_color': event.category.color if event.category else '#4A5568',
            'created_by_name': event.created_by.get_full_name() or event.created_by.username,
            'created_by_id': event.created_by.id,
            'academic_years': [ay['id'] for ay in academic_years_data],
            'academic_years_display': academic_years_data,
        })

    return JsonResponse(events_data, safe=False)

@api_auth_required
def api_event_history(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    if not is_editor(request.user) and (event.status == 'CANCELLED' or event.privacy == 'PRIVATE'):
        return JsonResponse({'error': 'You do not have permission to view this event history.'}, status=403)

    history = event.history_logs.select_related('user').order_by('-timestamp')
    history_data = []
    for log in history:
        history_data.append({
            'id': log.id,
            'user': log.user.get_full_name() or log.user.username if log.user else 'System',
            'action': log.action,
            'field_changed': log.field_changed,
            'old_value': log.old_value,
            'new_value': log.new_value,
            'timestamp': log.timestamp.strftime('%b %d, %Y, %I:%M %p'),
        })
    return JsonResponse(history_data, safe=False)

@login_required
def event_detail_view(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    if not is_editor(request.user) and (event.status == 'CANCELLED' or event.privacy == 'PRIVATE'):
        raise PermissionDenied("You do not have permission to view this event.")
    
    history_logs = event.history_logs.select_related('user').order_by('-timestamp')

    context = {
        'event': event,
        'history_logs': history_logs,
    }
    return render(request, 'events/event_detail.html', context)

@user_passes_test(is_editor)
def add_event(request):
    if request.method == 'POST':
        form = EventForm(request.POST)
        if form.is_valid():
            event = form.save(commit=False)
            event.created_by = request.user
            event.save()
            form.save_m2m()
            log_event_history(event, request.user, 'created')
            
            academic_years = form.cleaned_data.get('academic_years')
            if academic_years.exists():
                new_value = ', '.join(sorted(ay.name for ay in academic_years))
                changes = {'Academic Years': {'old': 'None', 'new': new_value}}
                log_event_history(event, request.user, 'updated', changes=changes)

            messages.success(request, 'Event added successfully.')
            return redirect('events:calendar')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field.replace('_', ' ').title()}: {error}")
            return redirect('events:calendar')
    return redirect('events:calendar')

@user_passes_test(is_editor)
def edit_event(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    if request.method == 'POST':
        form = EventForm(request.POST, instance=event)
        if form.is_valid():
            changes = {}
            if form.has_changed():
                for field_name in form.changed_data:
                    if field_name == 'academic_years':
                        old_academic_years = set(event.academic_years.values_list('name', flat=True))
                        new_academic_years = set(form.cleaned_data['academic_years'].values_list('name', flat=True))
                        if old_academic_years != new_academic_years:
                            old_value = ', '.join(sorted(list(old_academic_years))) or "None"
                            new_value = ', '.join(sorted(list(new_academic_years))) or "None"
                            changes['Academic Years'] = {'old': old_value, 'new': new_value}
                    else:
                        old_value = form.initial.get(field_name)
                        new_value = form.cleaned_data.get(field_name)
                        old_value_display = old_value
                        new_value_display = new_value

                        if isinstance(new_value, Model):
                            new_value_display = str(new_value)
                            if old_value:
                                try:
                                    old_value_display = str(new_value.__class__.objects.get(pk=old_value))
                                except new_value.__class__.DoesNotExist:
                                    old_value_display = "N/A"
                            else:
                                old_value_display = None
                        
                        if field_name in ['status', 'privacy']:
                            choices = dict(Event.STATUS_CHOICES if field_name == 'status' else Event.PRIVACY_CHOICES)
                            old_value_display = choices.get(old_value, old_value)
                            new_value_display = choices.get(new_value, new_value)

                        field_label = form.fields[field_name].label or field_name.replace('_', ' ').title()
                        
                        if str(old_value_display) != str(new_value_display):
                            changes[field_label] = {
                                'old': old_value_display or "Not set",
                                'new': new_value_display or "Not set"
                            }

            updated_event = form.save()

            if changes:
                log_event_history(updated_event, request.user, 'updated', changes=changes)

            messages.success(request, 'Event updated successfully.')
            return redirect('events:calendar')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field.replace('_', ' ').title()}: {error}")
            return redirect('events:calendar')
    return redirect('events:calendar')

@require_POST
@user_passes_test(is_chair)
def delete_event(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    event_title = event.title
    event.delete()
    messages.success(request, f"Event '{event_title}' and all its associated data have been permanently deleted.")
    
    return redirect('events:calendar')

@user_passes_test(is_editor)
def bulk_upload_events(request):
    if request.method == 'POST':
        form = BulkUploadForm(request.POST, request.FILES)
        if form.is_valid():
            csv_file = request.FILES['csv_file']
            
            # Imported here, not at module level: pandas loads numpy and its BLAS
            # thread pool, which every web worker would otherwise carry.
            import pandas as pd

            try:
                df = pd.read_csv(csv_file, keep_default_na=False, dtype=str)

                if df.empty:
                    messages.info(request, "The submitted CSV file is empty or contains only headers.")
                    return redirect('events:bulk_upload')

                required_headers = ['start_date', 'title', 'category']
                if not all(header in df.columns for header in required_headers):
                    missing = ", ".join([h for h in required_headers if h not in df.columns])
                    messages.error(request, f"CSV file is missing one or more required headers: {missing}.")
                    return redirect('events:bulk_upload')

                categories = {cat.name.lower(): cat for cat in EventCategory.objects.all()}
                academic_years_map = {ay.name: ay for ay in AcademicYear.objects.all()}
                
                created_count = 0
                errors = []

                for index, row in df.iterrows():
                    row_num = index + 2 
                    try:
                        title = row.get('title', '').strip()
                        start_date_str = row.get('start_date', '').strip()
                        category_name = row.get('category', '').strip()

                        if not title:
                            errors.append(f"Row {row_num}: 'title' is required.")
                            continue
                        if not start_date_str:
                            errors.append(f"Row {row_num}: 'start_date' is required.")
                            continue
                        if not category_name:
                            errors.append(f"Row {row_num}: 'category' is required.")
                            continue
                        
                        category_obj = categories.get(category_name.lower())
                        if not category_obj:
                            errors.append(f"Row {row_num}: Category '{category_name}' does not exist.")
                            continue

                        academic_years_str = row.get('academic_years', '').strip()
                        years_to_add = []
                        if academic_years_str:
                            year_codes = [code.strip().upper() for code in academic_years_str.split(',') if code.strip()]
                            invalid_codes = [code for code in year_codes if code not in academic_years_map]
                            if invalid_codes:
                                errors.append(f"Row {row_num}: Invalid academic year code(s): {', '.join(invalid_codes)}. Valid codes are: {', '.join(academic_years_map.keys())}.")
                                continue
                            years_to_add = [academic_years_map[code] for code in year_codes]

                        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
                        end_date_str = row.get('end_date', '').strip()
                        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date() if end_date_str else None

                        start_time_str = row.get('start_time', '').strip()
                        start_time = datetime.strptime(start_time_str, '%H:%M').time() if start_time_str else None

                        end_time_str = row.get('end_time', '').strip()
                        end_time = datetime.strptime(end_time_str, '%H:%M').time() if end_time_str else None

                        event = Event(
                            title=title,
                            description=row.get('description', '').strip() or None,
                            start_date=start_date,
                            end_date=end_date,
                            start_time=start_time,
                            end_time=end_time,
                            location=row.get('location', '').strip(),
                            category=category_obj,
                            created_by=request.user,
                        )
                        event.save()
                        
                        log_event_history(event, request.user, 'created')

                        if years_to_add:
                            event.academic_years.set(years_to_add)
                            new_value = ', '.join(sorted([ay.name for ay in years_to_add]))
                            changes = {'Academic Years': {'old': 'None', 'new': new_value}}
                            log_event_history(event, request.user, 'updated', changes=changes)

                        created_count += 1

                    except ValueError as e:
                        errors.append(f"Row {row_num}: Data format error. Ensure dates are YYYY-MM-DD and times are HH:MM. Details: {e}")
                    except Exception as e:
                        errors.append(f"Row {row_num}: An unexpected error occurred: {e}")

                if created_count > 0:
                    messages.success(request, f"Successfully uploaded {created_count} events.")
                if not created_count and not errors:
                    messages.info(request, "The CSV file was processed, but no new events were created.")
                if errors:
                    for error in errors:
                        messages.error(request, error)
                
                return redirect('events:bulk_upload')

            except Exception as e:
                messages.error(request, f"Failed to process file: {e}")
                return redirect('events:bulk_upload')
        else:
            for field, error_list in form.errors.items():
                for error in error_list:
                    messages.error(request, f"{field.title()}: {error}")
            return redirect('events:bulk_upload')
    else:
        form = BulkUploadForm()
    
    return render(request, 'events/bulk_upload.html', {'form': form})

@user_passes_test(is_chair)
def admin_view(request):
    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')

    today = date.today()
    default_start_date = date(today.year, 1, 1)
    default_end_date = date(today.year, 12, 31)

    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date() if start_date_str else default_start_date
    except (ValueError, TypeError):
        start_date = default_start_date

    try:
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date() if end_date_str else default_end_date
    except (ValueError, TypeError):
        end_date = default_end_date

    events = Event.objects.filter(
        start_date__gte=start_date,
        start_date__lte=end_date
    ).select_related(
        'category', 'created_by'
    ).prefetch_related(
        'academic_years'
    ).order_by('start_date', 'start_time')

    context = {
        'events': events,
        'start_date': start_date.strftime('%Y-%m-%d'),
        'end_date': end_date.strftime('%Y-%m-%d'),
        'is_editor': is_editor(request.user),
        'is_chair': is_chair(request.user),
    }
    return render(request, 'events/admin.html', context)

@require_POST
@user_passes_test(is_chair)
def bulk_action(request):
    action = request.POST.get('action')
    event_ids = request.POST.getlist('event_ids')

    if not action or not event_ids:
        messages.error(request, "No action selected or no events chosen.")
        return redirect('events:admin_view')

    queryset = Event.objects.filter(pk__in=event_ids)
    count = queryset.count()

    if action == 'delete':
        queryset.delete()
        messages.success(request, f"Successfully deleted {count} events.")
    elif action == 'make_public':
        queryset.update(privacy='PUBLIC')
        messages.success(request, f"Successfully made {count} events public.")
    elif action == 'make_private':
        queryset.update(privacy='PRIVATE')
        messages.success(request, f"Successfully made {count} events private.")
    elif action.startswith('status_'):
        status = action.split('_', 1)[1].upper()
        valid_statuses = [s[0] for s in Event.STATUS_CHOICES]
        if status in valid_statuses:
            queryset.update(status=status)
            status_display = status.replace('_', ' ').title()
            messages.success(request, f"Successfully changed status for {count} events to {status_display}.")
        else:
            messages.error(request, "Invalid status selected.")
    else:
        messages.error(request, "Invalid action selected.")

    return redirect('events:admin_view')

@user_passes_test(is_editor)
def download_sample_csv(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="sample_events.csv"'

    writer = csv.writer(response)
    writer.writerow(['start_date', 'end_date', 'start_time', 'end_time', 'title', 'description', 'location', 'category', 'academic_years'])
    
    return response